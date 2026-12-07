"""A registered T2 clone admits only the source state held at the trial's T1."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from evals.frontdoor import Admitted
from evals.journey_graph import Cause, JourneyGraph
from nora.analytics.rollup import MobilityRollup
from nora.config import AnalyticsConfig
from nora.domain.mobility import hour_of_week_bins
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import (
    CULTURE_REVISION,
    EXTRACTION,
    EXTRACTION_ATTEMPT,
    MESSAGES,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_OCCUPANCY,
    PRESENCE_PLACE_RHYTHM,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    ROW_HISTORY,
    SOURCE_HEALTH,
)
from nora.infra.sql.snapshot_at import seed
from nora.memory import wire
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.journey import envelope
from nora.subject.obtain import default_policy
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_mobility import MobilityRewind
from nora.subject.sandbox_registration import RegisteredTemplates, _registration_inputs
from nora.subject.sandbox_trial import trim_trial, verify_trial_cut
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
            assert await conn.scalar(sa.text("SELECT count(*) FROM graph_search")) == 2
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
        assert await conn.scalar(sa.text(
            "SELECT text FROM graph_search WHERE graph_id = :id"
        ), {"id": old_graph_id}) == "earlier body"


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
                )])
        assert states[0] == states[1]
        assert {row.body for row in states[0][0]} == {"earlier body", "held at the trial cut"}
        assert states[0][-1] == []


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
        projected = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == projected_id,
        ))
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


async def test_rewind_recomputes_occupancy_from_held_stays(registered_trial):
    url, trial, _, _ = registered_trial
    start = BEFORE_MS - 45 * 60_000
    end = BEFORE_MS - 20 * 60_000
    week = 7 * 86_400_000
    expected = hour_of_week_bins(start, end, "Asia/Hong_Kong")
    async with trial.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        async def placement(key: str, table: sa.Table) -> dict[str, str]:
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="aggregate", table_name=table.name,
            ))
            return {"unit": UNIT, "graph_id": key}

        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id="generated-subject", circle_id="generated-circle", build_id=build,
            build_lineage={}, lat=0, lng=0, radius_m=5, source_kind="unlabeled",
            place_confidence=0, first_seen_ts=start, last_seen_ts=end,
            recorded_at=T1, asserted_at=LATER,
            **await placement("generated-old-place", PRESENCE_DERIVED_PLACES),
        ).returning(PRESENCE_DERIVED_PLACES.c.id))
        await conn.execute(sa.insert(PRESENCE_STAYS), [
            {"subject_id": "generated-subject", "person_id": "generated-subject",
             "circle_id": "generated-circle", "build_id": build, "build_lineage": {},
             "started_ts": start + offset, "ended_ts": end + offset, "lat": 0, "lng": 0,
             "radius_m": 5, "fix_count": 3, "place_id": place,
             "recorded_at": datetime.fromtimestamp((end + offset) / 1000, UTC),
             "asserted_at": datetime.fromtimestamp((end + offset) / 1000, UTC),
             **await placement(f"generated-stay-{offset}", PRESENCE_STAYS)}
            for offset in (0, week)
        ])
        await conn.execute(sa.insert(PRESENCE_OCCUPANCY), [
            {"subject_id": "generated-subject", "place_id": place, "build_id": build,
             "build_lineage": {}, "recorded_at": T1, "updated_ts": end + week,
             "hour_of_week": hour, "dwell_ms": 2 * dwell,
             **await placement(f"generated-old-bin-{hour}", PRESENCE_OCCUPANCY)}
            for hour, dwell in expected.items()
        ])
        await conn.execute(sa.insert(PRESENCE_OCCUPANCY).values(
            subject_id="generated-subject", place_id=place, build_id=build,
            build_lineage={}, recorded_at=T1, updated_ts=end + week,
            hour_of_week=(next(iter(expected)) + 1) % 168, dwell_ms=60_000,
            **await placement("generated-obsolete-bin", PRESENCE_OCCUPANCY),
        ))
        corridor = await conn.scalar(sa.insert(PRESENCE_CORRIDORS).values(
            subject_id="generated-subject", build_id=build, build_lineage={},
            sequence=["generated road"], sample_count=4, first_seen_ts=start,
            last_seen_ts=start + week, recorded_at=T1,
            **await placement("generated-old-corridor", PRESENCE_CORRIDORS),
        ).returning(PRESENCE_CORRIDORS.c.id))
        await conn.execute(sa.insert(PRESENCE_TRIPS), [
            {"subject_id": "generated-subject", "person_id": "generated-subject",
             "circle_id": "generated-circle", "build_id": build, "build_lineage": {},
             "started_ts": start + offset, "ended_ts": start + offset + 1000,
             "distance_m": 100, "avg_speed_kmh": 6, "fix_count": 2,
             "sequence": ["generated road"], "corridor_id": corridor,
             "recorded_at": datetime.fromtimestamp((start + offset + 1000) / 1000, UTC),
             "asserted_at": datetime.fromtimestamp((start + offset + 1000) / 1000, UTC),
             **await placement(f"generated-trip-{offset}", PRESENCE_TRIPS)}
            for offset in (0, 120_000, 240_000, week)
        ])

    mobility = MobilityRewind()
    await trim_trial(url, BEFORE_MS, T2 + timedelta(days=7),
                     analytics=AnalyticsConfig(cluster_min_samples=1), mobility=mobility)
    assert mobility.deleted == {"presence_occupancy": 1}
    async with trial.connect() as conn:
        bins = PRESENCE_OCCUPANCY.c
        assert dict((await conn.execute(sa.select(
            bins.hour_of_week, bins.dwell_ms,
        ).where(bins.subject_id == "generated-subject"))).all()) == expected
        assert await conn.scalar(sa.select(sa.func.max(bins.updated_ts))) == end
        assert (await conn.scalars(sa.select(bins.unit).join(
            REGISTRY, (bins.graph_id == REGISTRY.c.id) & (bins.unit == REGISTRY.c.unit),
        ))).all() == [UNIT] * len(expected)
        rhythm = PRESENCE_PLACE_RHYTHM.c
        assert (await conn.execute(sa.select(rhythm.sample_count, rhythm.updated_ts))).one() == (
            1, end,
        )
        assert await conn.scalar(sa.select(PRESENCE_DERIVED_PLACES.c.last_seen_ts)) == end
        routes = PRESENCE_CORRIDORS.c
        assert (await conn.execute(sa.select(routes.sample_count, routes.last_seen_ts))).one() == (
            3, start + 240_000,
        )


async def test_chained_rewind_rebuilds_only_subjects_with_changed_sources(
    registered_trial, tmp_path, monkeypatch,
):
    source_url, root_engine, _, _ = registered_trial
    root = make_url(source_url).database
    assert root is not None
    affected, untouched = "generated-changed", "generated-untouched"
    start, end = BEFORE_MS - 60_000, BEFORE_MS - 1_000
    async with root_engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        for subject in (affected, untouched):
            place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id=subject, circle_id="generated-circle", build_id=build,
                build_lineage={}, lat=0, lng=0, radius_m=5, source_kind="unlabeled",
                place_confidence=0, first_seen_ts=start, last_seen_ts=end, recorded_at=T1,
            ).returning(PRESENCE_DERIVED_PLACES.c.id))
            windows = [(start, end, T1)]
            if subject == affected:
                windows.append((BEFORE_MS + 1, BEFORE_MS + 5, LATER))
            await conn.execute(sa.insert(PRESENCE_STAYS), [
                {"subject_id": subject, "person_id": subject, "circle_id": "generated-circle",
                 "build_id": build, "build_lineage": {}, "place_id": place,
                 "started_ts": lo, "ended_ts": hi, "recorded_at": at,
                 "lat": 0, "lng": 0, "radius_m": 5, "fix_count": 3}
                for lo, hi, at in windows
            ])
        await conn.execute(sa.update(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "presence_derived_places",
            ROW_HISTORY.c.image["subject_id"].as_string() == untouched,
        ).values(recorded_at=LATER))

    touched = []
    reconcile = MobilityRollup._reconcile_places

    async def record(self, **kwargs):
        touched.append(kwargs["subject_id"])
        return await reconcile(self, **kwargs)

    monkeypatch.setattr(MobilityRollup, "_reconcile_places", record)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack)
            analytics = AnalyticsConfig(cluster_min_samples=1)
            await templates.rewind_moments(source_url, root, (T2,), analytics=analytics)
            assert touched == []
            await templates.rewind_moments(source_url, root, (T2, T1), analytics=analytics)
    assert touched == [affected]
    cuts = [event for event in read_events(evidence.path) if event["kind"] == "moment.rewound"]
    assert [event["mobility_subjects"] for event in cuts] == [0, 1]
    assert cuts[0]["mobility_seconds"] == 0
    assert cuts[1]["mobility_seconds"] > 0


async def test_rewind_gate_refuses_future_mobility_without_changed_inputs(registered_trial):
    url, trial, _, _ = registered_trial
    async with trial.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id="generated-untouched", circle_id="generated-circle", build_id=build,
            build_lineage={}, lat=0, lng=0, radius_m=5, source_kind="unlabeled",
            place_confidence=0, first_seen_ts=BEFORE_MS - 1000, last_seen_ts=BEFORE_MS + 1,
            recorded_at=T1,
        ))
    mobility = MobilityRewind()
    with pytest.raises(EvidenceError, match=r"unreverted updates \(presence_derived_places=1\)"):
        await trim_trial(url, BEFORE_MS, T2, mobility=mobility)
    assert mobility.subjects == 0
    assert mobility.deleted == {}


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

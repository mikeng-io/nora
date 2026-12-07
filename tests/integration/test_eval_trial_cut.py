"""A registered T2 clone admits only the source state held at the trial's T1."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from evals.frontdoor import Admitted
from evals.journey_graph import Cause, JourneyGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import CULTURE_REVISION, MESSAGES
from nora.infra.sql.snapshot_at import seed
from nora.memory import wire
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import envelope
from nora.subject.obtain import default_policy
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import _registration_inputs
from nora.subject.sandbox_trial import trim_trial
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
            await trim_trial(clean_pg_url, BEFORE_MS, T2)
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
            await trim_trial(url, int(at.timestamp() * 1000), later)
            async with engine.connect() as conn:
                for name, (early, late) in expected.items():
                    relation = sa.table(name, *(sa.column(key) for key in early), schema="public")
                    rows = (await conn.execute(sa.select(relation))).mappings().all()
                    assert early in rows, name
                    assert late not in rows, name
                with pytest.raises(sa.exc.DBAPIError, match="computer_events is append-only"):
                    await conn.execute(sa.text("DELETE FROM computer_events"))
        finally:
            await engine.dispose()

"""Audit the committed writes made by a stubbed trial against its semantic clock."""

import importlib
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from evals.leak_scan import scan_requests
from evals.outcome import PASS
from nora.infra.sql import create_sql_engine
from nora.subject.eval_evidence import read_events
from nora.subject.trial_time_gate import cut_parameters, future_predicates, future_rows
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    GeneratedModel,
    case,
    evidence_run,
    judged,
    runner,
    say,
)


async def _trial_writes(engine, first_xid, bound):
    written = set()
    future = {}
    async with engine.connect() as conn:
        quote = conn.dialect.identifier_preparer.quote_identifier
        params = cut_parameters(bound, int(bound.timestamp() * 1000), bound)
        for (schema, table), checks in (await future_predicates(conn)).items():
            clocks = (*checks.creation, *checks.updates)
            if table == "registry":
                # Every registration written by this trial is a new observation.
                clocks = tuple(replace(clock, guard="") for clock in clocks)
            counters = ", ".join(f"count(*) FILTER (WHERE {clock.bounds()})" for clock in clocks)
            fields = f"count(*), {counters}" if counters else "count(*)"
            row = (await conn.execute(sa.text(
                f"SELECT {fields} FROM {quote(schema)}.{quote(table)} "  # noqa: S608
                "WHERE CAST(CAST(xmin AS text) AS bigint) > :first_xid"
            ), params | {"first_xid": first_xid})).one()
            if row[0]:
                written.add(table)
            future.update({f"{table}.{clock.name}": count for clock, count in
                           zip(clocks, row[1:], strict=True) if count})
    return written, future


async def test_trial_writers_use_the_subject_clock(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    model = GeneratedModel()
    run = runner(clean_pg_url, pg_template, model, tmp_path)
    compose, drive = run._compose, run._drive
    record_store = []
    errors = []

    async def sample(*args):
        # The eval subject suppresses the background health loop. Take one sample
        # through its production recorder before driving the stubbed turn.
        recorder = args[1].subject.deps.health_recorder
        assert recorder is not None
        await recorder.unknown("signal")
        return await drive(*args)

    async def measure(scenario, spec, bridge, rubrics, cut, startup):
        engine = create_sql_engine(spec.database_url)
        try:
            async with engine.begin() as conn:
                first = await conn.scalar(sa.text("SELECT pg_current_xact_id()::text"))
            started = time.monotonic()
            result = await compose(scenario, spec, bridge, rubrics, cut, startup)
            bound = cut + timedelta(seconds=time.monotonic() - started, milliseconds=1)
            record_store.append(await _trial_writes(engine, int(first), bound))
            return result
        except Exception as exc:
            errors.append(exc)
            raise
        finally:
            await engine.dispose()

    monkeypatch.setattr(run, "_compose", measure)
    monkeypatch.setattr(run, "_drive", sample)
    with evidence_run(tmp_path) as evidence:
        result = await run.run(case((say("ask"),), (judged("ask"),)))
    if errors:
        raise errors[0]
    assert result.verdict == PASS, result.error
    assert model.requests
    (written, future), = record_store
    assert {"source_health", "nora_act", "nora_act_outcome", "registry"} <= written
    assert not future, str(future)
    # A trial's calls are nobody's bill, so its copy of the record is left as it came.
    assert not {"model_call", "model_price"} & written
    scan = scan_requests(read_events(evidence.path))
    assert scan.requests and not (scan.leaks or scan.unavailable), scan


async def test_building_the_index_takes_no_trial_time(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    waited = [0.0]
    monkeypatch.setattr(
        importlib.import_module("nora.subject.obtain"), "monotonic",
        lambda: time.monotonic() + waited[0])
    run = runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path)
    index, drive = run._index_restored, run._drive
    started = []

    async def slow(*args):
        await index(*args)
        waited[0] += 2_100

    async def first(scenario, driver, facts, seed_cursor, clock):
        before = clock()
        waited[0] += 5
        started.append((before, clock() - before))
        return await drive(scenario, driver, facts, seed_cursor, clock)

    monkeypatch.setattr(run, "_index_restored", slow)
    monkeypatch.setattr(run, "_drive", first)
    with evidence_run(tmp_path):
        result = await run.run(case((say("ask"),), (judged("ask"),)))
    assert result.verdict == PASS, result.error
    (at, moved), = started
    assert timedelta() <= at - datetime.fromtimestamp(CUT_MS / 1000, UTC) < timedelta(minutes=1)
    assert moved >= timedelta(seconds=5)


async def test_clockless_channel_observation_is_covered_by_the_trial_cut(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    bound = datetime.fromtimestamp(1_800_000_000, UTC)
    try:
        async with engine.connect() as conn:
            predicates = await future_predicates(conn)
            assert not predicates[("public", "resource_channel_observation")].observed_sql()
            counts, _ = await future_rows(conn, bound, int(bound.timestamp() * 1000), bound)
            assert "resource_channel_observation" not in counts
    finally:
        await engine.dispose()


async def test_a_wake_scheduled_before_the_cut_may_be_due_after_it(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    bound = datetime.fromtimestamp(1_800_000_000, UTC)
    bound_ms = int(bound.timestamp() * 1000)
    try:
        async with engine.connect() as conn:
            for offset, expected in ((-1, 0), (1, 1)):
                await conn.execute(sa.text(
                    "INSERT INTO cognition_self_wake (unit, verb, transition, subject_rows, why, "
                    "at_ms, outcome, recorded_at) VALUES "
                    "('room', 'wake_at', 'created', '[]', 'later', :due, 'recorded', :recorded)"
                ), {"due": bound_ms + 3_600_000, "recorded": bound + timedelta(minutes=offset)})
                counts, _ = await future_rows(conn, bound, bound_ms, bound)
                assert counts.get("cognition_self_wake", 0) == expected
    finally:
        await engine.dispose()

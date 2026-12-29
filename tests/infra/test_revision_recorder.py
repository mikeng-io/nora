"""Record real corpus loads, edit the copies, then restore the load in force at each instant.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.revisions import RevisionRecorder
from nora.doctrine.loader import DoctrineStore
from nora.infra.sql import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore, content_sha256
from nora.infra.sql.snapshot_at import in_force, materialise
from nora.instructions import DreamerInstructions
from nora.obs.metrics import Metrics

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _clock(_engine: Any) -> datetime:
    """Match instruction loads' process clock, independently of Docker's clock."""
    return datetime.now(UTC)


async def test_each_load_is_recorded_and_in_force_answers_by_time(
    engine: Any, tmp_path: Path,
) -> None:
    doctrine_dir = tmp_path / "doctrine"
    dreamer_dir = tmp_path / "dreamer"
    shutil.copytree(REPO / "nora" / "doctrine", doctrine_dir)
    shutil.copytree(REPO / "nora" / "prompts" / "reflection", dreamer_dir)
    config = tmp_path / "config.toml"
    config.write_text("# a config\n", encoding="utf-8")
    policy = tmp_path / "policy.toml"
    policy.write_text("# a policy\n", encoding="utf-8")
    metrics = Metrics()
    doctrine = DoctrineStore(doctrine_dir, metrics=metrics)
    dreamer = DreamerInstructions(dreamer_dir, metrics=metrics)
    recorder = RevisionRecorder(
        store=SqlRevisionStore(engine), doctrine=doctrine, dreamer=dreamer,
        config_files=(("config.toml", config), ("policy.toml", policy)),
        metrics=metrics, manifest_path=tmp_path / "absent-version.json",
        hostname="test-host", environ={"NORA_GIT_SHA": "0" * 40},
    )

    # The deploy write fails at start (its table is briefly not there) and
    # is retried on the next tick, not lost.
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE deploy_revision RENAME TO deploy_revision_away"))
    await recorder.record_start(started_at=await _clock(engine))
    assert metrics.get("nora_revision_record_failures_total", kind="deploy") == 1
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE deploy_revision_away RENAME TO deploy_revision"))
    await recorder.poll()  # the deploy retried; no corpus moved, so no second row
    first = await _clock(engine)

    objective = sorted((dreamer_dir / "passes").glob("*.md"))[0]
    objective.write_text(objective.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    await recorder.poll()
    second = await _clock(engine)

    async with engine.connect() as conn:
        counts = dict((await conn.execute(sa.text(
            "SELECT corpus, count(*) FROM doctrine_revision GROUP BY corpus"
        ))).all())
        deploys = (await conn.execute(sa.text("SELECT count(*) FROM deploy_revision"))).scalar_one()
        then = await in_force(conn, first)
        now = await in_force(conn, second)
    assert counts == {"doctrine": 1, "dreamer": 2}
    assert deploys == 1  # written once on the retry, and not again on later ticks
    assert then.doctrine is not None and then.dreamer is not None
    assert then.doctrine.assembled_sha256 == doctrine.get(applies_to="tag").sha256
    assert now.dreamer is not None and now.dreamer.content_sha256 != then.dreamer.content_sha256
    assert then.config["identity.toml"] is None  # never recorded: unavailable, not guessed
    assert then.deploy is not None and then.deploy["manifest_status"] == "absent"
    assert then.deploy["git_sha"] == "0" * 40  # the baked sha, the manifest absent
    assert metrics.get("nora_revision_record_failures_total") == 1  # the one retried

    out = tmp_path / "restored"
    forced, _written = await materialise(engine, first, out)
    assert forced.missing() == ("identity.toml",)
    rel = objective.relative_to(dreamer_dir)
    restored = (out / "dreamer" / rel).read_text(encoding="utf-8")
    assert restored + "\n" == objective.read_text(encoding="utf-8")
    assert (out / "config.toml").read_text(encoding="utf-8") == "# a config\n"
    for path in doctrine_dir.rglob("*.md"):
        assert (out / "doctrine" / path.relative_to(doctrine_dir)).read_text(
            encoding="utf-8",
        ) == path.read_text(encoding="utf-8")


async def test_instruction_history_cuts_do_not_depend_on_database_clock(
    engine: Any, tmp_path: Path,
) -> None:
    def skew_clock(conn, cursor, statement, parameters, context, executemany):
        if statement == "SELECT clock_timestamp()":
            statement += " + interval '5 seconds'"
        return statement, parameters

    sa.event.listen(engine.sync_engine, "before_cursor_execute", skew_clock, retval=True)
    try:
        async with engine.connect() as conn:
            database_now = (await conn.execute(sa.text("SELECT clock_timestamp()"))).scalar_one()
        assert database_now > datetime.now(UTC) + timedelta(seconds=4)
        await test_each_load_is_recorded_and_in_force_answers_by_time(engine, tmp_path)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", skew_clock)


async def test_a_deploy_that_names_no_code_is_unavailable(engine: Any, tmp_path: Path) -> None:
    """An image built with no `NORA_GIT_SHA` and no manifest records a row
    with every identifier empty: that names no code, so it is missing."""
    store = SqlRevisionStore(engine)
    at = await _clock(engine)
    await store.record_deploy(
        started_at=at, manifest_status="absent", version=None, git_sha=None,
        built_at=None, image_id=None, hostname="h",
    )
    async with engine.connect() as conn:
        forced = await in_force(conn, await _clock(engine))
    assert forced.deploy is not None
    assert "deploy" in forced.missing()


_IDENTITY = """
[persons.miles]
name = "Miles"
[[persons.miles.signal]]
phone = "+85200000001"
[[persons.miles.life360]]
member_id = "member-miles"
circle_id = "circle-1"

[persons.ada]
name = "Ada"
[[persons.ada.signal]]
phone = "+85200000002"
"""


def _policy(*, location: bool) -> str:
    return (
        '[[conversations]]\nplatform = "signal"\nid = "room-1"\nlabel = "Room one"\n'
        f'persons = ["miles", "ada"]\nlocation = {"true" if location else "false"}\n'
    )


async def _reloading(engine: Any, tmp_path: Path) -> tuple[Any, Path, Metrics]:
    # The production holder, recording through the composition's writer, after
    # the start has been recorded.
    from nora.config.reload import ReloadFiles

    policy = tmp_path / "policy.toml"
    policy.write_text(_policy(location=False), encoding="utf-8")
    identity = tmp_path / "identity.toml"
    identity.write_text(_IDENTITY, encoding="utf-8")
    metrics = Metrics()
    files = ReloadFiles(policy_path=policy, identity_path=identity, ai_peer="nora",
                        metrics=metrics)
    store = SqlRevisionStore(engine)
    await files.record_with(store)
    at = await _clock(engine)
    for name, text in (("config.toml", "# file backend\n"),
                       ("policy.toml", _policy(location=False)), ("identity.toml", _IDENTITY)):
        await store.record_config(file=name, path=name, content=text, loaded_at=at, hostname="h")
    return files, policy, metrics


async def _policy_rows(engine: Any) -> list[str]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.text(
            "SELECT b.content FROM config_revision r JOIN revision_blob b "
            "ON b.sha256 = r.content_sha256 WHERE r.file = 'policy.toml' ORDER BY r.id"
        ))).scalars())


def _location(files: Any) -> bool:
    convo = files.policy.conversation("signal", "room-1")
    assert convo is not None
    return bool(convo.location)


async def test_a_hot_reload_that_changes_a_room_records_one_policy_revision(
    engine: Any, tmp_path: Path,
) -> None:
    files, policy, _ = await _reloading(engine, tmp_path)
    policy.write_text(_policy(location=True), encoding="utf-8")
    await files.apoll()
    assert _location(files) is True
    assert await _policy_rows(engine) == [_policy(location=False), _policy(location=True)]
    async with engine.connect() as conn:
        forced = await in_force(conn, await _clock(engine))
    assert forced.config["policy.toml"] is not None
    assert forced.config["policy.toml"].content_sha256 == content_sha256(_policy(location=True))


async def test_a_reload_is_readable_as_of_now_once_it_is_live(engine: Any, tmp_path: Path) -> None:
    from nora.app.audience import audience_at
    from nora.domain.ports import Roster
    from nora.infra.sql.room_roster import SqlRoomRosterStore

    files, policy, _ = await _reloading(engine, tmp_path)
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id="room-1",
        roster=Roster(available=True, members=(frozenset({"+85200000001"}),)),
        observed_at=await _clock(engine))
    policy.write_text(_policy(location=True), encoding="utf-8")
    await files.apoll()
    got = await audience_at(engine, platform="signal", conversation_id="room-1",
                            at=await _clock(engine))
    assert got.status == "ok"
    assert got.location is True


async def test_a_reload_whose_revision_write_fails_leaves_the_old_policy_live(
    engine: Any, tmp_path: Path,
) -> None:
    files, policy, metrics = await _reloading(engine, tmp_path)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision RENAME TO config_revision_away"))
    policy.write_text(_policy(location=True), encoding="utf-8")
    await files.apoll()
    assert _location(files) is False
    assert metrics.get("nora_config_reloads_total", file="policy.toml", outcome="unrecorded") == 1
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision_away RENAME TO config_revision"))
    await files.apoll()  # the next poll retries the same file
    assert _location(files) is True
    assert await _policy_rows(engine) == [_policy(location=False), _policy(location=True)]


async def test_a_recorded_holder_refuses_an_unrecorded_poll(engine: Any, tmp_path: Path) -> None:
    files, policy, _ = await _reloading(engine, tmp_path)
    policy.write_text(_policy(location=True), encoding="utf-8")
    with pytest.raises(RuntimeError):
        files.poll()
    assert _location(files) is False


async def test_reloading_an_unchanged_policy_records_nothing(engine: Any, tmp_path: Path) -> None:
    files, policy, metrics = await _reloading(engine, tmp_path)
    text = policy.read_text(encoding="utf-8")
    policy.write_text(text, encoding="utf-8")
    os.utime(policy, ns=(policy.stat().st_atime_ns, policy.stat().st_mtime_ns + 10**9))
    await files.apoll()
    assert await _policy_rows(engine) == [text]
    # A file that does change is still seen by the same holder.
    policy.write_text(_policy(location=True), encoding="utf-8")
    await files.apoll()
    assert len(await _policy_rows(engine)) == 2
    assert metrics.get("nora_config_reloads_total", file="policy.toml", outcome="applied") == 1


async def test_a_reload_that_fails_validation_records_nothing(engine: Any, tmp_path: Path) -> None:
    files, policy, metrics = await _reloading(engine, tmp_path)
    policy.write_text(_policy(location=True) + "persons = [\n", encoding="utf-8")
    await files.apoll()
    assert metrics.get("nora_config_reloads_total", file="policy.toml", outcome="refused") == 1
    assert await _policy_rows(engine) == [_policy(location=False)]


async def test_history_growth_is_exact_when_small_and_projected_from_a_few_pages_when_large(
    engine: Any,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO row_history (table_name, row_key, op, image, recorded_at) "
            "SELECT CASE WHEN i % 4 = 0 THEN 'edge' ELSE 'messages' END, "
            "jsonb_build_object('id', i), 'insert', "
            "jsonb_build_object('text', repeat('x', 900)), now() FROM generate_series(1, 8000) i"
        ))
    store = SqlRevisionStore(engine)
    exact = await store.history_sizes()
    assert (exact["edge"][0], exact["messages"][0]) == (2000, 6000)

    async with engine.connect() as conn:
        pages = (await conn.execute(sa.text(
            "SELECT pg_relation_size('row_history') / 8192"))).scalar_one()
    percents: list[float] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute", lambda *args: percents.extend(
        args[3] if "TABLESAMPLE" in args[2] else ()))
    sampled = await store.history_sizes(sample_pages=pages // 4)

    metrics = Metrics()
    recorder: Any = RevisionRecorder.__new__(RevisionRecorder)
    recorder._store, recorder._metrics = store, metrics
    await recorder.measure_history()
    told = metrics.render()
    assert 'nora_row_history_rows{table="edge"} 2000.0' in told
    assert 'nora_row_history_rows{table="entity"}' not in told  # not met is not a zero

    # It read a part. The numbers cannot tell: an estimate may hit the exact count.
    assert percents[0] == pytest.approx(25, abs=0.1)
    for table, (rows, size) in exact.items():
        assert sampled[table][0] == pytest.approx(rows, rel=0.4)
        assert sampled[table][1] == pytest.approx(size, rel=0.4)

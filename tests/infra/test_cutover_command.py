"""The catch-up's steps, run in order on two generated databases as the window runs them."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves the imported two-database fixture.
import argparse
import asyncio
import json
import traceback
from datetime import timedelta
from uuid import UUID

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.domain.reminders import Reminder, ReminderState
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.reminders import SqlReminderStore
from nora.infra.sql.schema import METADATA
from nora.memory.adapters import cutover, cutover_settle
from nora.memory.adapters.cutover import read_file, run_step
from nora.memory.adapters.register_stored import _registration_policy
from nora.persons import load_persons
from nora.subject import backfill_state
from tests.infra.cutover_import_fixtures import (
    PERSON_A,
    ROOM_A,
    T0,
    T_IMPORT,
    UNIT_A,
    UNIT_B,
    cutover_dbs,  # noqa: F401 — fixture
)

HOUR = timedelta(hours=1)
RETIRED = "generated-person-retired"
LATER, LATE = UUID(int=1), UUID(int=2)
_POLICY = f"""default = "deny"
[[conversations]]
platform = "signal"
id = "{ROOM_A}"
unit = "{UNIT_A}"
label = "Generated Alpha"
persons = ["{PERSON_A}"]
proactive = true
[[conversations]]
platform = "signal"
id = "generated-room-beta"
unit = "{UNIT_B}"
label = "Generated Beta"
persons = ["{PERSON_A}"]
"""
_IDENTITY = f"""[persons.{PERSON_A}]
name = "Generated"
former_person_ids = ["{RETIRED}"]
[[persons.{PERSON_A}.signal]]
uuid = "00000000-0000-4000-8000-000000000001"
"""


def _reminder(number: UUID, due, person: str) -> Reminder:
    return Reminder(
        id=number, requester_person_id=person, platform="signal", conversation_id=ROOM_A,
        conversation_type="group", text="Generated reminder", created_at=T0, due_at=due,
        state=ReminderState.PENDING, fired_at=None, outcome=None,
    )


class _Window:
    """One window's files and databases. `file` is the operator's JSON, edited between steps."""

    def __init__(self, tmp_path, cfg, finished, result) -> None:
        for name, text in (("policy.toml", _POLICY), ("identity.toml", _IDENTITY)):
            (tmp_path / name).write_text(text, encoding="utf-8")
        self.path = tmp_path / "cutover.json"
        self.cfg = cfg.model_copy(update={"identity_file": tmp_path / "identity.toml"})
        self.policy = _registration_policy(tmp_path / "policy.toml", None)
        self.finished, self.result = finished, result
        self.file = {
            "stop": T_IMPORT.isoformat(), "snapshot_at": T0.isoformat(),
            "self_ids": {"signal": ["generated-nora"]},
        }

    async def run(self, step: str, **changes):
        self.file.update(changes)
        self.path.write_text(json.dumps(self.file), encoding="utf-8")
        return await run_step(
            step, cfg=self.cfg, policy=self.policy, file=read_file(self.path),
            finished=self.finished, result=self.result,
        )


@pytest.fixture
async def window(tmp_path, example_config, cutover_dbs):
    finished, result, _ids = cutover_dbs
    await backfill_state.ensure_state(finished)
    async with finished.begin() as conn:
        await conn.execute(sa.insert(backfill_state.CURSOR), [
            {"unit": unit, "since": T0 - HOUR, "closed_until": T0 + HOUR}
            for unit in (UNIT_A, UNIT_B)
        ])
    store = SqlReminderStore(result)
    await store.create(_reminder(LATER, T_IMPORT + HOUR, RETIRED))
    await store.create(_reminder(LATE, T_IMPORT - HOUR, PERSON_A))
    return _Window(tmp_path, example_config, finished, result)


async def _digest(engine) -> dict[str, str]:
    async with engine.connect() as conn:
        return {
            name: repr(sorted(repr(tuple(row)) for row in await conn.execute(sa.select(table))))
            for name, table in METADATA.tables.items() if table.schema is None
        }


async def test_the_window_runs_to_a_clean_check_and_only_reads_the_finished_copy(window) -> None:
    before = await _digest(window.finished)
    imported = await window.run("import")
    assert imported.ok, imported

    plan = await window.run("plan")
    assert (plan.ok, plan.waiting) == (False, (f"due:{LATE}",))
    refused = await window.run("settle")
    assert (refused.ok, refused.counts) == (False, {"refused": "unruled"})

    ruled = await window.run("plan", due={str(LATE): "send"})
    assert (ruled.ok, ruled.waiting, ruled.counts["owed"]) == (True, (), 2)
    settled = await window.run("settle")
    assert settled.ok, settled
    check = await window.run("check")
    assert check.ok, check
    assert await _digest(window.finished) == before

    i = INTENTION.c
    async with window.result.connect() as conn:
        owed = set(await conn.scalars(sa.select(i.owed_to).where(
            i.writer == "cutover_settle", i.replaces.is_(None),
        )))
    assert owed == {PERSON_A}, "a retired id is owed to the person it became"


async def test_a_step_before_the_import_is_refused(window) -> None:
    for step in ("plan", "settle", "check"):
        report = await window.run(step)
        assert (report.ok, report.counts) == (False, {"refused": "not_imported"})


async def test_what_no_file_of_production_says_must_be_named(window) -> None:
    assert (await window.run("import")).ok
    accounts = await window.run("plan", self_ids={"signal": []})
    assert accounts.waiting == ("self_ids:signal",)
    async with window.finished.begin() as conn:
        await conn.execute(sa.delete(backfill_state.CURSOR).where(
            backfill_state.CURSOR.c.unit == UNIT_B,
        ))
    began = await window.run("plan", self_ids={"signal": ["generated-nora"]})
    assert began.waiting == (f"backfill_began:{UNIT_B}",)
    named = await window.run("plan", backfill_began={UNIT_B: T0.isoformat()})
    assert named.waiting == (f"due:{LATE}",)
    both = {UNIT_A: T0.isoformat(), UNIT_B: T0.isoformat()}
    overridden = await window.run("plan", backfill_began=both)
    assert (overridden.counts, overridden.waiting) == (
        {"refused": "invalid_ruling"}, (f"backfill_began:{UNIT_A}",),
    )


async def test_the_live_database_and_the_copy_itself_are_refused(window, monkeypatch) -> None:
    async with window.result.connect() as conn:
        name = await conn.scalar(sa.select(sa.func.current_database()))
    monkeypatch.setattr(cutover, "_LIVE", name)
    with pytest.raises(SystemExit, match="the live one"):
        await window.run("settle")
    monkeypatch.undo()
    window.finished, window.result = window.result, window.finished
    with pytest.raises(SystemExit, match="is a finished copy"):
        await window.run("import")
    window.finished = window.result
    with pytest.raises(SystemExit, match="one database"):
        await window.run("settle")


async def test_a_requester_the_identity_file_lost_is_listed(window) -> None:
    assert (await window.run("import")).ok
    window.cfg.identity_file.write_text(
        _IDENTITY.replace(f'former_person_ids = ["{RETIRED}"]\n', ""), encoding="utf-8",
    )
    for step in ("plan", "settle"):
        report = await window.run(step, due={str(LATE): "send"})
        assert (report.ok, report.waiting) == (False, (f"person:{RETIRED}",))


async def test_the_check_fails_before_the_settle_has_finished(window, monkeypatch) -> None:
    assert (await window.run("import")).ok
    unruled = await window.run("check")
    assert (unruled.ok, unruled.counts) == (False, {"refused": "unruled"})
    unsettled = await window.run("check", due={str(LATE): "send"})
    assert (unsettled.ok, "unfinished_settle" in unsettled.waiting) == (False, True)

    async def broken(engine, emission) -> None:
        raise RuntimeError("generated failure")

    monkeypatch.setattr(cutover_settle, "bootstrap_ready", broken)
    with pytest.raises(RuntimeError):
        await window.run("settle")
    monkeypatch.undo()
    assert (await window.run("check")).waiting == ("unfinished_settle",)


async def test_a_ruling_or_a_start_that_fits_nothing_is_refused_by_the_plan(window) -> None:
    assert (await window.run("import")).ok
    ruling = await window.run("plan", due={str(LATE): "send", str(LATER): "send"})
    assert (ruling.counts, ruling.waiting) == ({"refused": "invalid_ruling"}, (f"due:{LATER}",))
    start = await window.run("plan", due={}, backfill_began={"generated-typo": T0.isoformat()})
    assert start.waiting == ("backfill_began:generated-typo",)


async def test_a_finished_copy_without_cursors_needs_every_start(window) -> None:
    assert (await window.run("import")).ok
    async with window.finished.begin() as conn:
        await conn.execute(sa.text("DROP TABLE nora_eval_clock.backfill_cursor"))
    report = await window.run("plan")
    assert report.waiting == (f"backfill_began:{UNIT_A}", f"backfill_began:{UNIT_B}")


def test_an_unknown_key_or_a_time_without_a_zone_is_refused(tmp_path) -> None:
    good = {"stop": T_IMPORT.isoformat(), "snapshot_at": T0.isoformat(), "self_ids": {}}
    path = tmp_path / "cutover.json"
    for bad in ({**good, "disputs": {}}, {**good, "stop": "2026-06-01T11:00:00"},
                {**good, "due": {"r": "sned"}}):
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(SystemExit, match="unusable"):
            read_file(path)


async def test_a_post_of_someone_unknown_counts_as_opted_out(tmp_path) -> None:
    (tmp_path / "identity.toml").write_text(
        _IDENTITY.replace('name = "Generated"\n', 'name = "Generated"\nsocial = false\n'),
        encoding="utf-8",
    )
    access = IdentityAccess.for_files(load_persons(tmp_path / "identity.toml"), None)
    assert await cutover._opted_out(access, [PERSON_A, "generated-stranger"]) == {
        PERSON_A, RETIRED, "generated-stranger",
    }
    (tmp_path / "identity.toml").write_text(_IDENTITY, encoding="utf-8")
    access = IdentityAccess.for_files(load_persons(tmp_path / "identity.toml"), None)
    assert await cutover._opted_out(access, [PERSON_A]) == frozenset()


def test_a_wrong_file_is_refused_without_its_content(tmp_path) -> None:
    path = tmp_path / "secret.toml"
    for text in ('api_key = "generated-secret"', '{"generated-secret": "generated-secret"}'):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit) as refused:
            read_file(path)
        assert "generated-secret" not in str(refused.value)


async def test_the_command_opens_the_finished_copy_read_only(
    tmp_path, example_config_path, cutover_dbs, monkeypatch,
) -> None:
    finished, result, _ids = cutover_dbs
    for name, text in (("policy.toml", _POLICY), ("identity.toml", _IDENTITY)):
        (example_config_path.parent / name).write_text(text, encoding="utf-8")
    path = tmp_path / "cutover.json"
    path.write_text(json.dumps({
        "stop": T_IMPORT.isoformat(), "snapshot_at": T0.isoformat(), "self_ids": {},
    }), encoding="utf-8")
    for name, engine in ((cutover._FINISHED_URL, finished), ("DATABASE_URL", result)):
        monkeypatch.setenv(name, engine.url.render_as_string(hide_password=False))

    async def write(step, *, finished, result, **_inputs):
        for engine in (result, finished):
            async with engine.begin() as conn:
                await conn.execute(sa.text("CREATE TABLE generated_probe (id int)"))

    args = argparse.Namespace(
        step="import", config=example_config_path, cutover=path, channel_directory=None,
    )
    assert (await cutover._run(args)).ok
    monkeypatch.setattr(cutover, "run_step", write)
    with pytest.raises(sa.exc.DBAPIError, match="read-only"):
        await cutover._run(args)


def test_the_exit_code_says_whether_the_window_may_go_on(monkeypatch, tmp_path, capsys) -> None:
    async def step(args):
        return cutover.Report(args.step, args.step == "plan", {"n": 1})

    monkeypatch.setattr(cutover, "_run", step)
    argv = ["--cutover", str(tmp_path / "cutover.json")]
    assert [cutover.main([name, *argv]) for name in ("plan", "check")] == [0, 1]
    assert '"n": 1' in capsys.readouterr().out


async def test_a_database_error_names_the_place_and_never_the_row(
    cutover_dbs, monkeypatch, capsys,
) -> None:
    _, target, _ = cutover_dbs
    private = "generated private words"
    async with target.begin() as conn:
        await conn.execute(sa.text(
            "CREATE TABLE generated_probe"
            " (words text CONSTRAINT generated_rule CHECK (words = ''))",
        ))
    url = target.url.render_as_string(hide_password=False)

    async def step(_args):
        engine = create_sql_engine(url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text("INSERT INTO generated_probe VALUES (:w)"), {"w": private},
                )
        finally:
            await engine.dispose()

    monkeypatch.setattr(cutover, "_run", step)
    with pytest.raises(SystemExit) as stopped:
        await asyncio.to_thread(cutover.main, ["import", "--cutover", "unused.json"])
    assert str(stopped.value) == (
        "failed: import: a database error: CheckViolationError 23514 generated_probe generated_rule"
    )
    shown = "".join(traceback.format_exception(stopped.value)) + "".join(capsys.readouterr())
    assert private not in shown

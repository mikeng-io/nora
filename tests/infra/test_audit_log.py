"""The audit log in PostgreSQL: what its rules refuse, what one writer leaves in it for passes,
tools and calls of models, who may see an entry, and how entries are closed and forgotten."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from collections.abc import AsyncIterator
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from opentelemetry import trace
from sqlalchemy.exc import IntegrityError, ProgrammingError

from nora.agent.telemetry import protect_strands_telemetry
from nora.app.audit_log import AuditLogRecord, start_audit_log
from nora.app.runtime import BackgroundTasks
from nora.app.usage import start_usage
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.audit_log import AuditKind, Ending, Entry, Place, begin, happened, new_id
from nora.domain.usage import measured, usage_of_unit
from nora.engagement.pipeline import _settle_turn_pass
from nora.infra.sql.audit_log import NO_SIGN_FOR, Lost, SqlAuditLog
from nora.infra.sql.audit_log_reads import LoggedEntry, SqlAuditReads, Viewer
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.memory import WakeClosed, begin_pass_tool, note_pass_end, record_pass_tool
from nora.memory.app.act_scope import act_pass
from nora.memory.domain.acts import ActAuthority
from nora.memory.domain.admission_proposals import PassContext
from nora.obs.metrics import Metrics
from nora.people.app.client_sign_in import client_used
from nora.people.domain.audit_kinds import CLIENT_APPROVED
from nora.testing.scripted_agent import ScriptedTurn
from tests.fakes import SkippedTime
from tests.infra.test_a_unit_that_is_off import named
from tests.infra.test_retrieval_scope import UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_usage_record import untraced as untraced
from tests.infra.test_wake_runner import WakeModel, _stored_message, claim, observation, runner
from tests.process_logins import own_logins
from tests.unit.test_signoz_telemetry import _strands_provider as _strands_provider

OP, HOME, OURS, THEIRS, ROOM = (UUID(int=0x7000_8000_0000_0000_0000 + n) for n in range(5))
OUR, THEIR = Viewer(frozenset({"ours"})), Viewer(frozenset({"theirs"}))
OPERATOR = Viewer(frozenset({"ours", "theirs"}), instance=True)
ROWS = f"""
INSERT INTO managed_operation (id, operation_id, kind, state) VALUES ('{OP}', 'made', 'x', 'complete');
INSERT INTO resource (id, kind, slug, operation_id) VALUES
  ('{HOME}', 'instance', 'home', '{OP}'), ('{OURS}', 'unit', 'ours', '{OP}'),
  ('{THEIRS}', 'unit', 'theirs', '{OP}'), ('{ROOM}', 'room', NULL, '{OP}');
INSERT INTO unit (id) VALUES ('{OURS}'), ('{THEIRS}');
INSERT INTO room (id, unit_id, platform, location, ambient)
  VALUES ('{ROOM}', '{OURS}', 'signal', false, false);
INSERT INTO platform_address (platform, native_id, use, room_id, is_main)
  VALUES ('signal', 'made-up-room', 'room', '{ROOM}', true);
"""  # noqa: S608, E501 - ids made above
SAYS = {"en": "Watered", "zh-Hant-HK": "澆花", "zh-Hans": "浇花"}


class Logged:
    """A running process whose entries go to a database, and the reads of them."""

    def __init__(self, engine: Any, metrics: Metrics | None = None) -> None:
        self.engine, self.metrics = engine, metrics or Metrics()
        self.background = BackgroundTasks()
        start_usage(engine, self.metrics, self.background.spawn)
        self.record = start_audit_log(engine, self.metrics, self.background.spawn)
        self.reads = SqlAuditReads(engine)

    async def seen(self, viewer: Viewer = OPERATOR, **which: Any) -> list[LoggedEntry]:
        await self.background.drain()
        return await self.reads.logged_entries(viewer, limit=100, **which)

    async def story(self, viewer: Viewer = OPERATOR) -> tuple[LoggedEntry, list[LoggedEntry]]:
        [entry] = await self.seen(viewer)
        found = await self.reads.logged_entry(viewer, entry.id)
        assert found is not None
        return found

    async def run(self, statement: str, **values: Any) -> Any:
        async with self.engine.begin() as conn:
            found = await conn.execute(sa.text(statement), values)
            return found.all() if found.returns_rows else None

    def lost(self, stage: str = "audit_log") -> bool:
        return f'stage="{stage}"' in self.metrics.render()


@pytest.fixture
async def logged(clean_pg_url: str) -> AsyncIterator[Logged]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        async with engine.begin() as conn:
            for statement in filter(str.strip, ROWS.split(";")):
                await conn.execute(sa.text(statement))
        yield Logged(engine)
    finally:
        await engine.dispose()


def a_pass(
    unit: str = "ours", *, id_: str = "p1", direct: bool = False, occasion: Any = "called",
    room: str = "signal:made-up-room",
) -> Any:
    context = PassContext(unit, room, direct, occasion, "engagement", id_, *("",) * 8)
    return act_pass(ActAuthority(unit, room=room, pass_context=context))


async def use_tool(name: str = "web_search", status: str = "ok") -> None:
    use = {"toolUseId": name, "name": name, "input": {"q": "words nobody may read"}}
    begin_pass_tool(use)
    await record_pass_tool(use, status, [{"text": json.dumps({"status": status})}])


async def test_a_pass_is_one_entry_with_its_tools_and_calls_and_none_of_the_words(logged):
    with a_pass():
        await use_tool()
        with measured("talking", "made-up-model") as call:
            call.tell(input=100, output=7, cached=40)
    whole, parts = await logged.story()
    assert (whole.kind, whole.status, whole.cause, whole.unit, whole.room_id, whole.pass_id) == (
        "pass.answer", "success", "called", "ours", ROOM, "p1")
    assert whole.counts[("woke", "message")] == 1 and whole.duration_ms is not None
    tool, call = parts
    assert (tool.kind, tool.status, tool.targets) == ("tool.use", "success", ("web_search",))
    assert tool.counts == {("size", "asked"): 21, ("size", "answered"): 16}
    assert (call.kind, call.usage["output_tokens"], call.room_id) == ("model.call", 7, ROOM)
    assert {part.parent_id for part in parts} == {whole.id}
    held = [str(await logged.run(f"SELECT * FROM {table}")) for table in (  # noqa: S608
        "audit_log", "audit_log_target", "audit_log_count", "audit_log_usage")]
    assert not any("words nobody" in text for text in held)
    assert not logged.lost()


async def test_a_pass_and_its_span_name_each_other(logged, _strands_provider):
    with trace.get_tracer("made-up").start_as_current_span("turn"), a_pass():
        await use_tool()
    [entry] = await logged.seen()
    [span] = _strands_provider.get_finished_spans()
    assert span.attributes["nora.audit_log.entry"] == str(entry.id)
    assert entry.trace_id == format(span.context.trace_id, "032x")


async def test_a_pass_is_told_while_it_goes_on_and_its_end_is_added(logged):
    with a_pass():
        begin_pass_tool({"toolUseId": "1", "name": "web_search", "input": {}})
        whole, [tool] = await logged.story()
        assert (whole.status, whole.ended_at, tool.status) == (None, None, None)
        await record_pass_tool({"toolUseId": "1", "name": "web_search"}, "unavailable", None)
    whole, [tool] = await logged.story()
    assert (whole.status, tool.status, tool.status_code) == ("success", "failure", "unavailable")
    assert tool.counts == {("size", "asked"): 0, ("size", "answered"): 0}


@pytest.mark.parametrize(("word", "ended"), [
    (None, ("success", None)), ("silent", ("success", "silent")),
    ("timeout", ("failure", "timeout")), ("limit_turns", ("failure", "limit")),
    ("cancelled", ("failure", "stopped")), ("a word of tomorrow", ("failure", "error"))])
async def test_a_pass_says_how_it_ended(logged, word, ended):
    with a_pass():
        if word is not None:
            note_pass_end(word)
            note_pass_end("silent")  # said later, by one who knows less
    [entry] = await logged.seen()
    assert (entry.status, entry.status_code) == ended


@pytest.mark.parametrize(("reason", "put_off", "called", "ended"), [
    (None, False, True, ("success", None)), (None, False, False, ("success", "silent")),
    ("handler_error", False, True, ("failure", "error")),
    ("llm_error", False, True, ("failure", "provider")),
    ("cancelled", True, True, ("failure", "stopped")),
    ("veto", True, True, ("failure", "access_unread"))])
async def test_an_answer_is_told_as_its_turn_ended(logged, reason, put_off, called, ended):
    turn = ExitStack()
    turn.enter_context(a_pass())
    await _settle_turn_pass(
        failure_reason=reason, act_scope=turn, tag_id="t", put_off=put_off,
        handle=SimpleNamespace(deliverer=SimpleNamespace(called=called)))
    [entry] = await logged.seen()
    assert (entry.status, entry.status_code) == ended


@pytest.mark.parametrize(("error", "reason"), [
    (TimeoutError("words"), "timeout"), (asyncio.CancelledError(), "stopped"),
    (ValueError("words"), "error")])
async def test_a_pass_that_breaks_names_the_error_and_closes_its_tool(logged, error, reason):
    with pytest.raises(type(error)), a_pass():
        begin_pass_tool({"toolUseId": "1", "name": "web_search", "input": {}})
        raise error
    whole, [tool] = await logged.story()
    assert (whole.status_code, whole.error_type) == (reason, type(error).__name__)
    assert (tool.status, tool.status_code) == ("failure", "stopped")


@pytest.mark.parametrize(("error", "reason"), [
    (ConnectionError("words"), "provider"), (TimeoutError("words"), "timeout"),
    (type("Throttled", (Exception,), {})("words"), "rate_limited"), (ValueError("words"), "error")])
async def test_a_call_that_failed_says_why(logged, error, reason):
    with a_pass(), contextlib.suppress(type(error)), measured("talking", "made-up-model"):
        raise error
    _, [call] = await logged.story()
    assert (call.status, call.status_code) == ("failure", reason)


async def test_a_reflection_says_what_woke_it_what_it_saw_and_what_came_of_it(
    scenario, untraced,
):
    logged = Logged(scenario.engine)
    protect_strands_telemetry()
    await _stored_message(scenario, "said", "The dinner is on Friday.")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_stimulus (unit, kind, graph_id, eligible_at, source) "
            "VALUES (:unit, 'new_item', 'said', now(), 'messages')"), {"unit": UNIT})
        wake = claim(observation("said"))
        await conn.execute(sa.text(
            "INSERT INTO graph_stimulus_claim (unit, kind, graph_id, occurrence, claimant, "
            "pass_id, state, claimed) VALUES (:unit, 'new_item', 'said', '', 'reflection', :pass, "
            "'claimed', now())"), {"unit": UNIT, "pass": wake.pass_id})
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_read", {"id": "said"})])])
    assert await runner(scenario, model).run(wake) == WakeClosed()
    whole, parts = await logged.story()
    assert (whole.kind, whole.status, whole.cause) == ("pass.reflection", "success", "wake")
    assert whole.counts[("woke", "new_item")] == 1 and whole.counts[("saw", "item")] >= 1
    assert (whole.counts[("came", "claim")], whole.counts[("came", "message")]) == (0, 0)
    assert [part.kind for part in parts] == ["model.call", "tool.use", "model.call"]
    assert parts[1].targets == ("graph_read",)


async def test_what_a_stop_broke_off_is_left_to_a_restart(logged):
    logged.record.stopping()
    with pytest.raises(asyncio.CancelledError), a_pass():
        raise asyncio.CancelledError
    assert [entry.status_code for entry in await logged.seen()] == ["restart"]


@pytest.mark.parametrize("kind", ["called", "live", "proactive", "wake", "review"])
async def test_a_private_room_leaves_what_a_model_used_and_nothing_that_leads_there(logged, kind):
    with a_pass(direct=True, occasion=kind, id_="theirs-alone"):
        await use_tool()
        with measured("talking", "made-up-model"):
            pass
    with usage_of_unit(None), measured("listening", "ears"):
        pass
    assert await logged.seen() == []
    [row] = await logged.run("SELECT count(*), count(DISTINCT kind), min(kind), count(unit_id), "
                             "count(room_id), count(parent_id), count(pass_id), count(trace_id), "
                             "count(cause) FROM audit_log")
    assert tuple(row) == (2, 1, "model.call", 0, 0, 0, 0, 0, 0)
    assert await logged.run("SELECT * FROM audit_log_count") == []
    assert await logged.run("SELECT * FROM audit_log_target") == []
    assert len(await logged.run("SELECT * FROM audit_log_usage")) == 2


async def test_a_kind_that_a_new_module_declares_needs_no_migration_and_no_table(logged):
    watered = AuditKind("garden.watered", SAYS, (6003, 99), of="plant", why=frozenset({"too_wet"}))
    happened(watered, actor="service", target="fern", counts={("came", "litre"): 2})
    happened(watered, Place("ours"), actor="service", status="failure", reason="too_wet")
    failed, done = await logged.seen(kinds=["garden.watered"])
    assert (done.targets, done.counts, done.unit) == (("fern",), {("came", "litre"): 2}, None)
    assert (failed.status_code, failed.unit) == ("too_wet", "ours")


async def test_where_nobody_keeps_a_log_everything_goes_on():
    async def outside() -> bool:
        with a_pass():
            await use_tool()
        return begin(AuditKind("garden.watered", SAYS, (6003, 99)), Place("ours")) is None

    assert await asyncio.create_task(outside())


#: Every reading there is, each asked for an entry of `ours` that it would tell.
READINGS = {
    "logged_entries": lambda reads, viewer, entry: reads.logged_entries(viewer, limit=9),
    "logged_entry": lambda reads, viewer, entry: reads.logged_entry(viewer, entry.id),
    "logged_pass": lambda reads, viewer, entry: reads.logged_pass(viewer, "p1"),
}


async def test_every_reading_is_asked_about():
    public = {name for name, _ in inspect.getmembers(SqlAuditReads, inspect.isfunction)
              if not name.startswith("_")}
    assert public == READINGS.keys(), "a new reading is entered above, so that it is tried"


@pytest.mark.parametrize("name", READINGS)
async def test_no_reading_tells_who_may_not_see_it(logged, name):
    with a_pass():
        await use_tool()
    [entry] = await logged.seen()
    assert await READINGS[name](logged.reads, OUR, entry)
    for other in (THEIR, Viewer(), Viewer(instance=True)):
        assert not await READINGS[name](logged.reads, other, entry)


@pytest.mark.parametrize("name", READINGS)
async def test_what_is_of_a_unit_that_is_off_is_told_to_nobody_and_kept(logged, name):
    with a_pass():
        await use_tool()
    [entry] = await logged.seen()
    named(logged.engine, "theirs")
    assert await logged.seen() == []
    for viewer in (OUR, OPERATOR):
        assert not await READINGS[name](logged.reads, viewer, entry)
    named(logged.engine, "ours", "theirs")
    assert await READINGS[name](logged.reads, OUR, entry)


async def test_what_belongs_to_no_unit_is_told_to_who_looks_after_the_instance(logged):
    happened(AuditKind("garden.watered", SAYS, (6003, 99)), actor="service")
    with a_pass("not_on_record"):
        await use_tool()
    assert await logged.seen(OUR) == []
    entries = await logged.seen(Viewer(instance=True))
    assert [(entry.kind, entry.unit) for entry in entries] == [
        ("pass.answer", None), ("garden.watered", None)]
    assert len((await logged.reads.logged_entry(OPERATOR, entries[0].id))[1]) == 1
    assert not logged.lost() and not logged.lost("audit_log_whole")


async def test_a_client_somebody_allowed_is_told_to_them_alone(logged):
    client = UUID(int=7)
    await logged.run("INSERT INTO managed_person (person_id) VALUES ('alice'), ('bob')")
    happened(CLIENT_APPROVED, actor="person", person="alice", object_id=client)
    alice = Viewer(person="alice")
    [entry] = await logged.seen(alice)
    assert (entry.kind, entry.actor, entry.status, entry.targets) == (
        "sign_in.client_approved", "person", "success", (str(client),))
    assert await logged.reads.logged_entry(alice, entry.id) is not None
    everything = Viewer(frozenset({"ours", "theirs"}), instance=True, person="bob")
    for other in (everything, OPERATOR, Viewer(person="nobody"), Viewer()):
        assert await logged.seen(other) == []
        assert await logged.reads.logged_entry(other, entry.id) is None
    assert not logged.lost()


async def test_an_entry_stays_with_the_unit_its_room_was_in(logged):
    with a_pass():
        pass
    await logged.seen()
    await logged.run("UPDATE room SET unit_id = :to", to=THEIRS)
    with a_pass("theirs", id_="p2"):
        pass
    # The file still says another unit than the room's row: the room is not named, so the entry
    # goes to no unit by it.
    with a_pass("ours", id_="p3"):
        pass
    assert [(one.pass_id, one.room_id) for one in await logged.seen(OUR)] == [
        ("p3", None), ("p1", ROOM)]
    assert [one.pass_id for one in await logged.seen(THEIR)] == ["p2"]


async def test_a_part_without_its_whole_keeps_its_tokens_and_is_counted(logged):
    with a_pass():
        await logged.background.drain()
        await logged.run("DELETE FROM audit_log")
        with measured("talking", "made-up-model") as call:
            call.tell(input=9, output=9)
    entries = await logged.seen()
    assert [(one.kind, one.usage["output_tokens"]) for one in entries] == [("model.call", 9)]
    assert logged.lost("audit_log_whole")


async def test_one_entry_the_database_refuses_costs_itself_alone(logged):
    good = AuditKind("garden.watered", SAYS, (6003, 99))
    happened(good, actor="service")
    happened(good, actor="somebody")  # type: ignore[arg-type]
    happened(good, actor="service")
    assert len(await logged.seen()) == 2 and logged.lost()


async def test_a_log_that_is_away_costs_the_entries_and_not_the_pass(logged):
    await logged.run("ALTER TABLE audit_log RENAME TO audit_log_away")
    with a_pass():
        await use_tool()
    await logged.background.drain()
    assert logged.lost()
    await logged.run("ALTER TABLE audit_log_away RENAME TO audit_log")
    with a_pass(id_="p2"):
        pass
    assert [entry.pass_id for entry in await logged.seen()] == ["p2"]


async def test_only_what_a_run_that_is_gone_left_open_is_closed(logged):
    ours = SqlAuditLog(logged.engine, "nora", "1.0.1")
    await ours.sign()
    opened = {}
    for name, ended, quiet in (("runs", False, timedelta(0)), ("stopped", True, timedelta(hours=1)),
                               ("died", False, NO_SIGN_FOR + timedelta(minutes=1)),
                               ("slow", False, NO_SIGN_FOR - timedelta(minutes=1))):
        run, opened[name] = new_id(datetime.now(UTC) - timedelta(hours=2)), new_id(
            datetime.now(UTC) - timedelta(hours=1, minutes=30))
        await logged.run(
            "INSERT INTO service_instance (id, service, version, last_sign_at, ended_at) VALUES "
            "(:run, 'nora', '1.0.0', now() - CAST(:quiet AS interval), "
            "CASE WHEN :ended THEN now() - CAST(:quiet AS interval) END)",
            run=run, quiet=quiet, ended=ended)
        await logged.run(
            "INSERT INTO audit_log (id, kind, actor, service_instance_id, unit_id) "
            "VALUES (:id, 'pass.answer', 'nora', :run, :unit)",
            id=opened[name], run=run, unit=OURS)
    assert await ours.close_left() == 2
    entries = {entry.id: entry for entry in await logged.seen()}
    told = {name: (entries[id_].status, entries[id_].status_code) for name, id_ in opened.items()}
    assert told == {"runs": (None, None), "slow": (None, None),
                    "stopped": ("failure", "restart"), "died": ("unknown", "lost")}
    assert all(one.ended_at is None or one.ended_at >= one.began_at for one in entries.values())
    # The one held for dead was not: its true end comes, once.
    end = "UPDATE audit_log SET status = :s, status_code = NULL WHERE id = :id"
    await logged.run(end, s="success", id=opened["died"])
    with pytest.raises(IntegrityError):
        await logged.run(end, s="failure", id=opened["died"])


async def test_a_run_that_stops_leaves_nothing_open_and_the_next_release_is_named(logged):
    entry = a_pass()
    entry.__enter__()
    await logged.background.cancel_all()
    await logged.record.close()
    later = SqlAuditLog(logged.engine, "nora", "9.9.9")
    await later.sign()
    [left] = await logged.reads.logged_entries(OPERATOR, limit=9)
    assert (left.status, left.status_code, left.next_version) == ("failure", "restart", "9.9.9")
    with pytest.raises(GeneratorExit):
        entry.gen.throw(GeneratorExit)


class HungStore:
    """A database that takes what it is asked and never answers, from `until` rows on."""

    def __init__(self, until: int) -> None:
        self.until, self.wrote, self.ended = until, 0, False

    async def write(self, rows: Any) -> Lost:
        if self.wrote >= self.until:
            await asyncio.Event().wait()
        self.wrote += len(rows)
        return Lost()

    async def end_run(self) -> None:
        self.ended = True
        await asyncio.Event().wait()


@pytest.mark.parametrize(("until", "lost"), [(0, 1000), (400, 600), (1000, 0)])
async def test_a_stop_waits_once_for_a_database_that_hangs(monkeypatch, until, lost):
    monkeypatch.setattr("nora.app.audit_log._WRITE_SECONDS", 0.2)
    metrics, store = Metrics(), HungStore(until)
    record = AuditLogRecord(store, metrics, spawn=lambda writing: writing.close())  # type: ignore[arg-type]
    for _ in range(1000):
        record.add(Entry(new_id(), AuditKind("garden.watered", SAYS, (6003, 99)), Place(),
                         "service", ending=Ending()))
    with SkippedTime() as time_:
        await record.close()
    assert time_.passed == 0.2
    assert store.ended is (lost == 0)
    assert metrics.get("nora_errors_total", stage="audit_log") == lost


async def test_a_process_that_was_paused_does_not_close_its_own_work(logged):
    entry = a_pass()
    entry.__enter__()
    await logged.background.drain()
    paused = "UPDATE service_instance SET last_sign_at = now() - interval '25 minutes'"
    await logged.run(paused)
    await logged.record.prune_all()
    # Nor does another process, which now hears that it goes on.
    assert await SqlAuditLog(logged.engine, "nora", "1.0.1").close_left() == 0
    assert [one.status for one in await logged.seen()] == [None]
    await logged.run(paused)
    assert await logged.record._store.close_left() == 0
    entry.__exit__(None, None, None)
    assert [one.status for one in await logged.seen()] == ["success"]


async def test_an_end_is_never_before_its_beginning(logged):
    kind, before = AuditKind("garden.watered", SAYS, (6003, 99)), timedelta(hours=1)
    happened(kind, actor="service", began=datetime.now(UTC) + before)
    going_on = begin(kind, Place(), actor="service")
    logged.record.end(going_on.entry, Ending(at=datetime.now(UTC) - before))
    written = begin(kind, Place(), actor="service")
    await logged.background.drain()
    logged.record.end(written.entry, Ending(at=datetime.now(UTC) - before))
    entries = await logged.seen()
    assert [one.ended_at == one.began_at for one in entries] == [True] * 3
    assert not logged.lost()


async def test_what_is_counted_twice_leaves_nothing_open(logged):
    kind = AuditKind("garden.watered", SAYS, (6003, 99))
    going_on = begin(kind, Place(), actor="service", counts={("came", "litre"): 2})
    await logged.background.drain()
    going_on.end(counts={("came", "litre"): 3, ("came", "leaf"): 1})
    [entry] = await logged.seen()
    assert (entry.status, entry.counts) == ("success", {("came", "litre"): 2, ("came", "leaf"): 1})


async def test_an_error_whose_name_is_no_plain_word_costs_the_name_alone(logged):
    going_on = begin(AuditKind("garden.watered", SAYS, (6003, 99)), Place(), actor="service")
    going_on.end("failure", "error", error=type("a made-up name", (Exception,), {})())
    [entry] = await logged.seen()
    assert (entry.status, entry.error_type) == ("failure", None)


async def test_entries_go_after_thirteen_months_and_what_pointed_at_them_stays(logged, monkeypatch):
    monkeypatch.setattr("nora.infra.sql.audit_log._BATCH", 10)
    run = SqlAuditLog(logged.engine, "nora", "1.0.0")
    await run.sign()
    old = [new_id(datetime.now(UTC) - timedelta(days=400, minutes=n)) for n in range(25)]
    young = new_id(datetime.now(UTC) - timedelta(days=390))
    for id_, parent in (*((one, None) for one in old), (young, old[0])):
        await logged.run(
            "INSERT INTO audit_log (id, kind, actor, service_instance_id, unit_id, parent_id) "
            "VALUES (:id, 'tool.use', 'nora', :run, :unit, :parent)",
            id=id_, run=run.id, unit=OURS, parent=parent)
        await logged.run("INSERT INTO audit_log_count VALUES (:id, 'came', 'x', 1)", id=id_)
    assert await run.forget_old() == 25
    assert [tuple(row) for row in await logged.run(
        "SELECT id, parent_id FROM audit_log")] == [(young, None)]
    assert len(await logged.run("SELECT * FROM audit_log_count")) == 1


async def test_each_process_writes_by_its_login_and_none_can_delete_or_rewrite(
    logged, clean_pg_url,
):
    with own_logins(clean_pg_url) as logins:
        main = serve_every_unit(create_sql_engine(logins["main"]))
        bridge = create_sql_engine(logins["presence"])
        try:
            process = Logged(main)
            with a_pass():
                await use_tool()
            assert len(await process.seen()) == 1
            assert not process.lost()
            assert await process.record.prune_all() == 0
            by = await logged.run("SELECT DISTINCT written_by FROM audit_log")
            assert by[0].written_by.endswith("_main")
            other = Logged(bridge)
            for statement in (
                "DELETE FROM audit_log", "UPDATE audit_log SET kind = 'x.y'",
                "UPDATE audit_log SET written_by = 'x'", "UPDATE audit_log_count SET n = 0",
                "DELETE FROM audit_log_usage", "SELECT audit_log_forget_old(1)",
                "SELECT audit_log_close_left(interval '0', uuidv7())",
                "UPDATE service_instance SET written_by = 'x'",
            ):
                with pytest.raises(ProgrammingError, match="permission denied"):
                    await other.run(statement)
        finally:
            await main.dispose()
            await bridge.dispose()


async def test_a_process_ends_only_what_its_own_login_wrote(logged, clean_pg_url):
    going = a_pass()
    ends = "UPDATE audit_log SET ended_at = now() + interval '1 hour', status = 'success'"
    stops = "UPDATE service_instance SET ended_at = now()"
    with own_logins(clean_pg_url) as logins:
        main = serve_every_unit(create_sql_engine(logins["main"]))
        bridge = create_sql_engine(logins["presence"])
        try:
            other, process = Logged(bridge), Logged(main)
            going.__enter__()
            await process.background.drain()
            for statement in (ends, stops):
                with pytest.raises(IntegrityError, match="another login"):
                    await other.run(statement)
            # A table of its own session does not make it the owner.
            with pytest.raises(IntegrityError, match="another login"):
                async with bridge.begin() as conn:
                    await conn.execute(sa.text(
                        "CREATE TEMP TABLE pg_class AS SELECT 'public.audit_log'::regclass::oid "
                        "AS oid, CURRENT_USER::regrole::oid AS relowner"))
                    await conn.execute(sa.text(ends))
            assert [one.status for one in await process.seen()] == [None]
            # Its own it ends, by itself and without the right to close what others left.
            [[run]] = await other.run("INSERT INTO service_instance (id, service, version) VALUES "
                                      "(uuidv7(), 'presence', '1.0.0') RETURNING id")
            left = SqlAuditLog(bridge, "presence", "1.0.0")
            left.id = left._run["id"] = run
            await other.run(NORA.format(run=run, ours=OURS))
            await left.end_run()
            told = {one.kind: one.status_code for one in await process.seen()
                    if one.status is not None}
            assert told == {"pass.answer": "restart"}
            # What a bridge left when it died is closed by the main process.
            await other.run(NORA.format(run=run, ours=OURS))
            assert await process.record._store.close_left() == 1
        finally:
            await main.dispose()
            await bridge.dispose()


#: Tables of a session's own that say what whoever made them would like to be true.
FORGED = """
CREATE TEMP TABLE audit_log ON COMMIT DROP AS
  SELECT id, 'service' AS actor, unit_id, true AS unplaced,
  SESSION_USER::text AS written_by FROM public.audit_log;
CREATE TEMP TABLE service_instance ON COMMIT DROP AS
  SELECT id, SESSION_USER::text AS written_by
  FROM public.service_instance;
CREATE TEMP TABLE room ON COMMIT DROP AS
  SELECT id, CAST('{theirs}' AS uuid) AS unit_id FROM public.room;
CREATE TEMP TABLE pg_class ON COMMIT DROP AS
  SELECT oid, CURRENT_USER::regrole::oid AS relowner
  FROM pg_catalog.pg_class
"""
COUNTS = "INSERT INTO public.audit_log_count VALUES ('{%s}', 'came', 'message', 99)"
TARGETS = ("INSERT INTO public.audit_log_target (entry_id, position, type, name) "
           "VALUES ('{%s}', 1, 'tool', 'made_up')")
USES = "INSERT INTO public.audit_log_usage (entry_id, job, model) VALUES ('{%s}', 'talking', 'm')"


@contextlib.asynccontextmanager
async def beside_main(logged: Logged, url: str) -> AsyncIterator[tuple[Any, dict[str, UUID]]]:
    """The engine of a bridge, and what it and the main process wrote."""
    with own_logins(url) as logins:
        main = serve_every_unit(create_sql_engine(logins["main"]))
        bridge = create_sql_engine(logins["presence"])
        try:
            ids = {"ours": OURS, "theirs": THEIRS, "room": ROOM}
            for who, engine in (("main", main), ("own", bridge)):
                process, run = Logged(engine), SqlAuditLog(engine, "nora", "1.0.0")
                await run.sign()
                ids[f"{who}_run"] = run.id
                [[ids[f"{who}_entry"]]] = await process.run(
                    NORA.format(run=run.id, ours=OURS) + " RETURNING id")
                [[ids[f"{who}_private"]]] = await process.run(
                    f"{E_}) VALUES ('model.call', 'nora', '{run.id}') RETURNING id")
            yield bridge, ids
        finally:
            await main.dispose()
            await bridge.dispose()


async def as_bridge(bridge: Any, ids: dict[str, UUID], statement: str, *, forged: bool) -> Any:
    async with bridge.begin() as conn:
        for made in FORGED.split(";") if forged else ():
            await conn.execute(sa.text(made.format(**ids)))
        return (await conn.execute(sa.text(statement.format(**ids)))).one_or_none()


@pytest.mark.parametrize("forged", [False, True], ids=["plain", "forged tables"])
async def test_a_login_adds_nothing_to_what_another_wrote_or_to_a_private_call(
    logged, clean_pg_url, forged,
):
    another, private = "another login", "has no"
    async with beside_main(logged, clean_pg_url) as (bridge, ids):
        told = []
        for statement, rule in (
            *((part % who, another) for part in (COUNTS, TARGETS, USES)
              for who in ("main_entry", "main_private")),
            (COUNTS % "own_private", private), (TARGETS % "own_private", private),
            (E_.replace("INTO ", "INTO public.") + ", unit_id) VALUES ('pass.answer', 'nora', "
             "'{main_run}', '{ours}')", "of another login"),
        ):
            try:
                await as_bridge(bridge, ids, statement + " RETURNING 1", forged=forged)
                told.append((statement, "was taken"))
            except IntegrityError as exc:
                if rule not in str(exc):
                    told.append((statement, str(exc)))
        assert told == []
        for part in (COUNTS, TARGETS, USES):  # to its own it may
            assert await as_bridge(
                bridge, ids, part % "own_entry" + " RETURNING 1", forged=forged)


async def test_no_table_of_a_session_says_where_an_entry_belongs(logged, clean_pg_url):
    async with beside_main(logged, clean_pg_url) as (bridge, ids):
        row = await as_bridge(
            bridge, ids, "INSERT INTO public.audit_log (kind, actor, service_instance_id, unit_id, "
            "room_id, parent_id) VALUES ('tool.use', 'nora', '{own_run}', '{theirs}', '{room}', "
            "'{own_private}') RETURNING unit_id, parent_id", forged=True)
        assert tuple(row) == (OURS, None)


async def test_nobody_takes_back_that_something_was_taken_up(logged, clean_pg_url):
    with own_logins(clean_pg_url) as logins:
        main = create_sql_engine(logins["main"])
        try:
            process = Logged(main)
            with a_pass():
                await use_tool()
            await process.background.drain()
            await process.run("UPDATE audit_log SET taken_up_by_id = parent_id")
            with pytest.raises(IntegrityError, match="not written again"):
                await process.run("UPDATE audit_log SET taken_up_by_id = NULL "
                                  "WHERE parent_id IS NOT NULL")
        finally:
            await main.dispose()


async def test_the_first_id_of_a_moment_before_1970_is_the_first_of_all(logged):
    [[first]] = await logged.run("SELECT audit_log_first_id('1969-12-31 00:00:00+00')")
    assert first == UUID(int=0)


E_ = "INSERT INTO audit_log (kind, actor, service_instance_id"
NORA = E_ + ", unit_id) VALUES ('pass.answer', 'nora', '{run}', '{ours}')"


@pytest.mark.parametrize(("statement", "rule"), [
    (E_ + ") VALUES ('Garden', 'service', '{run}')", "ck_audit_log_kind"),
    (E_ + ") VALUES ('x.y', 'somebody', '{run}')", "ck_audit_log_actor"),
    (E_ + ") VALUES ('x.y', 'service', NULL)", "service_instance_id"),
    (E_ + ", id) VALUES ('x.y', 'service', '{run}', gen_random_uuid())", "ck_audit_log_id"),
    (E_ + ", ended_at) VALUES ('x.y', 'service', '{run}', now())", "ck_audit_log_ended"),
    (E_ + ", duration_ms) VALUES ('x.y', 'service', '{run}', 1)", "ck_audit_log_goes_on"),
    (E_ + ", status, ended_at, error_type) VALUES ('x.y', 'service', '{run}', 'failure', now(), "
     "'bad key given')", "ck_audit_log_error_type"),
    (E_ + ", status, ended_at, error_type) VALUES ('x.y', 'service', '{run}', 'success', now(), "
     "'TimeoutError')", "ck_audit_log_error"),
    (E_ + ", trace_id) VALUES ('x.y', 'service', '{run}', repeat('a', 32))",
     "ck_audit_log_trace_span"),
    (E_ + ") VALUES ('tool.use', 'nora', '{run}')", "ck_audit_log_private"),
    (E_ + ", cause) VALUES ('model.call', 'nora', '{run}', 'called')", "ck_audit_log_private"),
    (E_ + ", unit_id, unplaced) VALUES ('x.y', 'nora', '{run}', '{ours}', true)",
     "ck_audit_log_unplaced"),
    ("UPDATE audit_log SET status = 'success', ended_at = began_at - interval '1 second' "
     "WHERE id = '{whole}'", "ck_audit_log_order"),
    ("UPDATE audit_log SET kind = 'x.y'", "not written again"),
    ("UPDATE audit_log SET parent_id = '{private}' WHERE id = '{whole}'", "not written again"),
    ("INSERT INTO audit_log_count VALUES ('{private}', 'woke', 'message', 1)", "has no"),
    ("INSERT INTO audit_log_target (entry_id, position, type) VALUES ('{private}', 1, 'room')",
     "has no"),
    ("INSERT INTO audit_log_target (entry_id, position, type, name) VALUES ('{whole}', 1, 'tool', "
     "'what somebody said')", "ck_audit_log_target_name"),
    ("INSERT INTO audit_log_target (entry_id, position, type, name, resource_id) VALUES "
     "('{whole}', 1, 'room', 'x', '{ours}')", "ck_audit_log_target_one"),
    ("INSERT INTO audit_log_usage (entry_id, job, model, input_tokens, cached_tokens, "
     "cache_write_tokens) VALUES ('{whole}', 'talking', 'm', 10, 6, 6)",
     "ck_audit_log_usage_of_input"),
    ("DELETE FROM unit WHERE id = '{ours}'", "fkey"),
])
async def test_the_database_refuses(logged, statement, rule):
    run = SqlAuditLog(logged.engine, "nora", "1.0.0")
    await run.sign()
    names = {"run": run.id, "ours": OURS}
    [[whole]] = await logged.run(NORA.format(**names) + " RETURNING id")
    [[private]] = await logged.run(
        (E_ + ") VALUES ('model.call', 'nora', '{run}') RETURNING id").format(**names))
    with pytest.raises(IntegrityError, match=rule):
        await logged.run(statement.format(**names, whole=whole, private=private))


async def test_nothing_is_part_of_a_private_rooms_call(logged):
    run = SqlAuditLog(logged.engine, "nora", "1.0.0")
    await run.sign()
    [[private]] = await logged.run(
        f"{E_}) VALUES ('model.call', 'nora', '{run.id}') RETURNING id")
    [[parent]] = await logged.run(f"{E_}, unit_id, parent_id) VALUES ('tool.use', 'nora', "
                                  f"'{run.id}', '{OURS}', '{private}') RETURNING parent_id")
    assert parent is None


@pytest.mark.parametrize("sign_in", [str(UUID(int=0x7000_8000_0000_0000_0009)), "model-1"])
async def test_what_an_mcp_client_did_names_the_sign_in_it_came_through(
    logged: Logged, sign_in: str,
) -> None:
    """So a grant somebody was tricked into tells each thing that was done by it."""
    caller = Caller(CallerKind.MCP, person_id="made-up-person", client_sign_in_id=sign_in,
                    kinds=frozenset({"intake.stop"}))
    await logged.run("INSERT INTO managed_person (person_id) VALUES ('made-up-person')")
    for outcome in OperationOutcome:
        client_used(caller, "intake.stop", outcome)
    told = await logged.seen(Viewer(person="made-up-person"))
    assert {entry.targets for entry in told} == {("intake.stop", sign_in)}
    assert len(told) == len(OperationOutcome)
    everything = Viewer(frozenset({"ours", "theirs"}), instance=True, person="bob")
    for other in (everything, OPERATOR, Viewer(person="nobody")):
        assert await logged.seen(other) == []
    rows = await logged.run("""
        SELECT l.kind, l.status, l.status_code, t.position, t.role, t.type,
               coalesce(t.name, t.object_id::text) AS named
        FROM audit_log l JOIN audit_log_target t ON t.entry_id = l.id
        ORDER BY l.id, t.position""")
    assert {row.kind for row in rows} == {"sign_in.client_used"}
    assert {tuple(row)[3:] for row in rows} == {
        (1, "target", "operation", "intake.stop"), (2, "related", "client_sign_in", sign_in)}
    assert len(rows) == 2 * len(OperationOutcome)
    assert [(row.status, row.status_code) for row in rows if row.position == 1] == [
        ("success", None), ("success", None), ("failure", "denied"), ("failure", "refused"),
        ("failure", "refused"), ("unknown", "unfinished"), ("unknown", "unconfirmed"),
        ("failure", "unavailable")]

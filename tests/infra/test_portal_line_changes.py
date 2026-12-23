"""A new line of a portal room, or the end of a turn it is owed, tells its owner's open streams, and
nobody else's, that `graph` `messages` changed, from the writer's own transaction through Postgres
and the real stream.

Nothing waits on a notice that must not come: a test that expects silence publishes a marker after
the write, reads up to it, then lets the stream's grid run before it looks. Placeholders.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.access import IdentityAccess
from nora.app.api import live_changes
from nora.conversation import DirectChangeAudience
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.documents import DocumentChangeAudience
from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import CHANGES_CHANNEL, Change, ChangeKind, decode_change, line_change
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, Verdict
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.infra.sql.bridge_store import BridgeWork, SqlBridgeStore
from nora.infra.sql.changes import ChangeListener, publish
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.web.v1 import ChangeHub, ChangeTimings
from nora.web.v1.changes import ChangeStream, notice_frame
from nora.web.v1.changes_route import ChangesRoute, add_changes_path
from tests.infra.test_live_changes_pg import _Heard
from tests.infra.test_portal_room_lines import FORMER, MS, _store
from tests.infra.test_portal_room_lines import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER, PERSON, ROOM, UNIT, Scenario

TIMINGS = ChangeTimings(keepalive=10.0, decide=0.05, check=0.4, check_timeout=0.3, life=100.0,
                        per_person=3, total=8, slow_bound=10)
MARKER = line_change("fixture-nobody")  # a line no stream's person owns
MESSAGES_FRAME = notice_frame(ContractName.GRAPH, "messages", ChangeKind.CONTENT_CHANGED)
ACCESS_FRAME = notice_frame(ContractName.GRAPH, "messages", ChangeKind.ACCESS_CHANGED)
LATER = datetime(2027, 6, 1, tzinfo=UTC)  # after every line, so a read at once knows each one


class _Access:
    """The real file access, with `direct` that can be taken away or made unanswerable."""

    def __init__(self, real: IdentityAccess) -> None:
        self.real = real
        self.denied: set[str] = set()
        self.broken = False  # answers neither allowed nor denied
        self.explodes = False  # fails outright

    async def check(self, *, scope: Any, person_id: str, permit: str) -> CheckResult:
        if self.explodes:
            raise RuntimeError(f"synthetic failure of {person_id}")
        if self.broken:
            return CheckResult(Verdict.UNAVAILABLE)
        if person_id in self.denied:
            return CheckResult(Verdict.DENIED)
        return await self.real.check(scope=scope, person_id=person_id, permit=permit)

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return await self.real.former_persons(person_id)


@dataclass
class Live:
    scenario: Scenario
    access: _Access
    hub: ChangeHub
    heard: _Heard

    async def until_marker(self) -> list[Change | str]:
        """Everything heard before a marker published now; Postgres keeps commit order."""
        async with self.scenario.engine.begin() as conn:
            await publish(conn, MARKER)
        seen: list[Change | str] = []
        while (item := await asyncio.wait_for(self.heard.changes.get(), 15)) != MARKER:
            seen.append(item)
        return seen

    async def stream(self, person: str) -> tuple[asyncio.Task[None], asyncio.Queue[bytes]]:
        caller = Caller(kind=CallerKind.PERSON, person_id=person, session_id=f"sess-{person}")
        stream = await self.hub.open(caller, lambda: caller)
        assert isinstance(stream, ChangeStream)
        sent: asyncio.Queue[bytes] = asyncio.Queue()
        return asyncio.get_running_loop().create_task(stream.run(sent.put)), sent

    async def quiet(self, *sent: asyncio.Queue[bytes]) -> list[Change | str]:
        """What was published before the marker, once every stream's grid and a check ran: none
        of the given streams was sent a frame."""
        published = await self.until_marker()
        await asyncio.sleep(TIMINGS.check * 2)
        assert all(queue.empty() for queue in sent)
        return published


@pytest.fixture
async def live(scenario: Scenario, clean_pg_url: str) -> AsyncIterator[Live]:
    access = _Access(IdentityAccess.for_files(scenario.persons, scenario.policy))
    hub = ChangeHub({ContractName.GRAPH: DirectChangeAudience(access, lambda: UNIT)}, TIMINGS)
    heard = _Heard(hub)
    listener = ChangeListener(listen_dsn(clean_pg_url), heard, health_interval=0.2,
                              health_timeout=1.0, backoff=(0.05,))
    await listener.start()
    assert await heard.state() is True
    try:
        yield Live(scenario, access, hub, heard)
    finally:
        await hub.shutdown()
        await listener.close()


def _message(platform: str, room: str, kind: str, sender: str, body: str,
             at_ms: int = MS) -> NormalizedMessage:
    return NormalizedMessage(platform, room, kind, sender, None, at_ms, body, {},
                             admitted_unit=UNIT)


async def _line(scenario: Scenario, holder: str, body: str, *, nora: bool = False,
                at_ms: int = MS, persons: Persons | None = None, **hooks: Any) -> int:
    """One line of `holder`'s portal room, theirs or Nora's, through the real record store."""
    return await _store(scenario, persons).append(
        message=_message(PORTAL, holder, "dm", "nora" if nora else holder, body, at_ms),
        is_nora=nora, person_id=None if nora else holder, delivery_status=DeliveryStatus.SENT,
        **hooks)


def _reads(scenario: Scenario) -> DirectTranscriptReads:
    return DirectTranscriptReads(
        access=IdentityAccess.for_files(scenario.persons, scenario.policy),
        primary_unit=lambda: UNIT, rows=SqlTranscriptHistory(scenario.engine),
        screen=lambda _text: None, clock=lambda: LATER,
    )


async def _texts(scenario: Scenario, holder: str) -> list[str]:
    read = await _reads(scenario).list_messages(holder, room="portal")
    assert read.payload is not None
    return [str(m.text) for m in read.payload.items]


# --- done when 1 -------------------------------------------------------------


async def test_a_line_of_her_portal_room_sends_ada_one_notice_and_a_read_then_shows_it(
    live: Live,
) -> None:
    ada_task, ada = await live.stream(OTHER)
    _, ben = await live.stream(PERSON)  # connected the whole time

    await _line(live.scenario, OTHER, "Generated words of hers")
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    assert await _texts(live.scenario, OTHER) == ["Generated words of hers"]

    await _line(live.scenario, OTHER, "Generated words of Nora", nora=True, at_ms=MS + 1)
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    assert await _texts(live.scenario, OTHER) == [
        "Generated words of Nora", "Generated words of hers"]

    await live.quiet(ada, ben)  # no third notice for Ada, none at all for Ben
    assert not ada_task.done()


# --- done when 2 -------------------------------------------------------------


async def test_a_group_line_a_signal_private_line_an_unowned_line_and_a_rollback_send_nothing(
    live: Live,
) -> None:
    store = _store(live.scenario)
    store._direct_owner = _owner_of_everything  # a Signal private line that has an owner
    ada_task, ada = await live.stream(OTHER)

    await store.append(message=_message("signal", ROOM, "group", OTHER, "Generated group words"),
                       person_id=OTHER, delivery_status=DeliveryStatus.SENT)
    await store.append(message=_message("signal", "fixture-address", "dm", OTHER, "Generated"),
                       person_id=OTHER, delivery_status=DeliveryStatus.SENT)
    store._direct_owner = None  # a portal line whose holder is not known
    await store.append(message=_message(PORTAL, OTHER, "dm", OTHER, "Generated unowned"),
                       person_id=OTHER, delivery_status=DeliveryStatus.SENT)

    async def refuse(_conn: Any, _row_id: int) -> None:
        raise RuntimeError("synthetic failure after the insert")

    with pytest.raises(RuntimeError):
        await _line(live.scenario, OTHER, "Generated rolled back", tx_hook=refuse)

    async with live.scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES)) == 3
    assert await live.quiet(ada) == []  # nor did the listener hear any of the four
    assert not ada_task.done()


async def _owner_of_everything(_platform: str, _address: str) -> str:
    return OTHER


# --- done when 3 -------------------------------------------------------------


async def test_a_person_merged_since_is_told_of_lines_and_turns_under_both_ids(live: Live) -> None:
    before = Persons({**live.scenario.persons.by_person,
                      FORMER: PersonRef(FORMER, "Fixture before")}, {})
    _, ada = await live.stream(OTHER)  # the merge is already known to the person's access

    await _line(live.scenario, FORMER, "Generated words before the merge", persons=before)
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    await _line(live.scenario, OTHER, "Generated words after the merge")
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    assert await _texts(live.scenario, OTHER) == [
        "Generated words after the merge", "Generated words before the merge"]
    await _claimed_turn(live.scenario, FORMER)  # a turn owed since before the merge
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME


# --- done when 4 -------------------------------------------------------------


async def test_taking_direct_away_is_access_changed_and_then_silence(live: Live) -> None:
    ada_task, ada = await live.stream(OTHER)
    live.access.denied.add(OTHER)

    assert await asyncio.wait_for(ada.get(), 15) == ACCESS_FRAME  # at the next fixed check
    await _line(live.scenario, OTHER, "Generated words after it was taken")
    await live.quiet(ada)
    assert not ada_task.done()


async def test_a_person_never_allowed_direct_is_told_of_nothing(live: Live) -> None:
    async def _says_every_portal_line_is_theirs(platform: str, address: str) -> str | None:
        return address if platform == PORTAL else None

    store = _store(live.scenario)
    store._direct_owner = _says_every_portal_line_is_theirs
    task, ben = await live.stream(PERSON)  # PERSON may not talk with Nora directly

    await store.append(message=_message(PORTAL, PERSON, "dm", PERSON, "Generated words"),
                       person_id=PERSON, delivery_status=DeliveryStatus.SENT)
    async with live.scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(MESSAGES.c.direct_owner)) == PERSON
    await live.quiet(ben)
    assert not task.done()


async def test_access_that_cannot_answer_is_no_reach_and_ends_a_stream_unnoticed(
    live: Live,
) -> None:
    task, ada = await live.stream(OTHER)
    live.access.broken = True

    await _line(live.scenario, OTHER, "Generated words while it was down")
    await asyncio.wait_for(task, 15)  # the next check could not answer, so the stream ends
    assert ada.empty()
    caller = Caller(kind=CallerKind.PERSON, person_id=OTHER, session_id="sess-again")
    assert await live.hub.open(caller, lambda: caller) is None  # and no new baseline is made


# --- done when 5 -------------------------------------------------------------


async def test_the_notice_logs_metrics_and_spans_name_no_person_room_line_or_text(
    live: Live, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, provider, metrics = InMemorySpanExporter(), TracerProvider(), Metrics()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    caplog.set_level(logging.DEBUG)
    store = _store(live.scenario)
    store._metrics = metrics
    task, ada = await live.stream(OTHER)
    row_id = await store.append(
        message=_message(PORTAL, OTHER, "dm", OTHER, "Generated secret words"),
        person_id=OTHER, delivery_status=DeliveryStatus.SENT)
    frame = await asyncio.wait_for(ada.get(), 15)
    live.access.explodes = True
    await asyncio.wait_for(task, 15)

    # The whole frame: no line id has a place in it.
    assert json.loads(frame.removeprefix(b"data: ")) == {
        "contract": "graph", "collection": "messages", "kind": "content_changed"}
    records = [r.getMessage() for r in caplog.records]
    assert "direct audience unanswered: RuntimeError" in records  # what is searched was written
    ours = [m for r, m in zip(caplog.records, records, strict=True) if r.name.startswith("nora")]
    assert not [m for m in ours if str(row_id) in m.split()]
    told = " ".join(records) + metrics.render() + repr(
        [(s.name, dict(s.attributes or {})) for s in exporter.get_finished_spans()])
    for secret in (OTHER, PERSON, FORMER, ROOM, UNIT, "Generated secret words"):
        assert secret not in told
    provider.shutdown()


# --- a turn taken up, put back and ended ---------------------------------------


async def _claim(scenario: Scenario, holder: str, platform: str = PORTAL) -> BridgeWork | None:
    return await SqlBridgeStore(scenario.engine).claim_next(
        owner="fixture-runner", platform=platform, conversation_id=holder)


async def _claimed_turn(
    scenario: Scenario, holder: str, platform: str = PORTAL, kind: str = "turn",
) -> BridgeWork:
    """A turn owed in `holder`'s room on `platform`, claimed as a runner claims it."""
    async with scenario.engine.begin() as conn:
        await SqlBridgeStore(scenario.engine).enqueue_work(
            conn, event_id=None, kind=kind, ordinal=0, platform=platform, account_key=platform,
            conversation_id=holder, payload={})
    work = await _claim(scenario, holder, platform)
    assert work is not None
    return work


async def _end(scenario: Scenario, work: BridgeWork, state: str, *, stale: bool = False) -> bool:
    async with scenario.engine.begin() as conn:
        return await SqlBridgeStore(scenario.engine).finish_work(
            conn, work.id, generation=work.generation - stale, state=state)


async def _put_back(scenario: Scenario, work: BridgeWork, *, stale: bool = False) -> None:
    await SqlBridgeStore(scenario.engine).repark_work(
        work.id, generation=work.generation - stale, seconds=0)


async def _lease_passes(scenario: Scenario, work: BridgeWork) -> int:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE bridge_work SET leased_until = now() - interval '1 second' WHERE id = :id"),
            {"id": work.id})
    return await SqlBridgeStore(scenario.engine).expire_leases()


async def test_every_change_of_a_portal_turn_tells_its_person_once(live: Live) -> None:
    scenario = live.scenario
    ada_task, ada = await live.stream(OTHER)
    _, ben = await live.stream(PERSON)

    async def told() -> None:
        assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
        assert await live.quiet(ada, ben) == [line_change(OTHER)]  # published once, for Ada

    work = await _claimed_turn(scenario, OTHER)
    await told()
    await _put_back(scenario, work)
    await told()
    work = await _claim(scenario, OTHER)
    await told()
    assert work is not None and await _lease_passes(scenario, work) == 1
    await told()
    work = await _claim(scenario, OTHER)
    await told()
    assert work is not None and await _end(scenario, work, "retryable_failure")
    await told()
    work = await _claim(scenario, OTHER)
    await told()
    assert work is not None and await _end(scenario, work, "done")
    await told()
    assert not ada_task.done()


async def test_other_work_a_refused_fence_and_an_empty_claim_tell_nobody(live: Live) -> None:
    scenario = live.scenario
    portal = await _claimed_turn(scenario, OTHER)
    assert len(await live.until_marker()) == 1  # the claim itself, told before Ada listens
    ada_task, ada = await live.stream(OTHER)

    for platform, kind in (("signal", "turn"), (PORTAL, "ingest")):
        await _put_back(scenario, await _claimed_turn(scenario, OTHER, platform, kind))
        again = await _claim(scenario, OTHER, platform)
        assert again is not None and await _lease_passes(scenario, again) == 1
        last = await _claim(scenario, OTHER, platform)
        assert last is not None and await _end(scenario, last, "done")
    assert not await _end(scenario, portal, "done", stale=True)
    await _put_back(scenario, portal, stale=True)
    assert await _claim(scenario, OTHER) is None

    assert await live.quiet(ada) == []
    assert not ada_task.done()


# --- done when 6 -------------------------------------------------------------


@pytest.mark.parametrize("payload", [
    {"contract": "graph", "collections": ["documents"], "scope": [OTHER]},
    {"contract": "graph", "collections": ["messages"], "scope": [OTHER, ROOM]},
    {"contract": "graph", "collections": ["messages"], "scope": []},
])
async def test_a_graph_payload_outside_the_shape_counts_as_missed(
    live: Live, payload: dict[str, Any],
) -> None:
    assert decode_change(json.dumps(payload)) is None
    task, ada = await live.stream(OTHER)
    async with live.scenario.engine.begin() as conn:
        await conn.execute(sa.text("SELECT pg_notify(:c, :p)"),
                           {"c": CHANGES_CHANNEL, "p": json.dumps(payload)})

    assert await live.until_marker() == ["missed"]
    await asyncio.wait_for(task, 15)  # every open stream closes and reads again
    assert ada.empty()


# --- wiring ------------------------------------------------------------------


async def test_live_changes_has_both_audiences_when_given_the_direct_access() -> None:
    direct, unit = _Access.__new__(_Access), (lambda: UNIT)
    both = live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                        authority=None, direct_access=direct, primary_unit=unit)  # type: ignore[arg-type]
    audiences = both.hub.audiences
    assert isinstance(audiences[ContractName.FILES], DocumentChangeAudience)
    assert isinstance(audiences[ContractName.GRAPH], DirectChangeAudience)
    alone = live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                         authority=None)  # type: ignore[arg-type]
    assert set(alone.hub.audiences) == {ContractName.FILES}
    with pytest.raises(ValueError):
        live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                     authority=None, direct_access=direct)  # type: ignore[arg-type]


async def test_one_stream_hears_of_documents_and_lines_each_on_its_own(live: Live) -> None:
    room = ("signal", ROOM)

    async def rooms(_person: str) -> frozenset[tuple[str, str]]:
        return frozenset({room})

    live.hub.audiences[ContractName.FILES] = DocumentChangeAudience(rooms)
    task, ada = await live.stream(OTHER)
    live.access.denied.add(OTHER)

    # Losing `direct` is told for the messages alone.
    assert await asyncio.wait_for(ada.get(), 15) == ACCESS_FRAME
    async with live.scenario.engine.begin() as conn:
        await publish(conn, Change(ContractName.FILES, ("documents",), room))
    await _line(live.scenario, OTHER, "Generated words she is not told of")
    assert await asyncio.wait_for(ada.get(), 15) == notice_frame(
        ContractName.FILES, "documents", ChangeKind.CONTENT_CHANGED)
    await live.quiet(ada)
    assert not task.done()


async def test_the_contract_document_lists_the_graph_notice_beside_the_files_one(
    live: Live,
) -> None:
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = {}

    async def _noop() -> None:
        return None

    add_changes_path(paths, schemas, ChangesRoute(hub=live.hub, start=_noop, stop=_noop))

    listed = paths["/v1/changes"]["get"]["responses"]["200"]["content"]["text/event-stream"]
    assert [part["$ref"] for part in listed["schema"]["anyOf"]] == [
        "#/components/schemas/changes.notice", "#/components/schemas/changes.line_notice",
        "#/components/schemas/changes.holdings_notice"]
    for name, contract in (("notice", "files"), ("line_notice", "graph"),
                           ("holdings_notice", "graph")):
        assert schemas[f"changes.{name}"]["properties"]["contract"]["const"] == contract
    assert schemas["changes.line_notice"]["properties"]["collection"]["const"] == "messages"
    assert schemas["changes.holdings_notice"]["properties"]["collection"]["enum"] == [
        "holdings", "threads"]
    assert schemas["changes.notice"]["properties"]["collection"]["enum"] == [
        "documents", "revisions"]

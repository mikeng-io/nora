"""A new line of a portal room tells its owner's open streams, and nobody else's, that `graph`
`messages` changed, from the append's own transaction through Postgres and the real stream.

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

from nora.access import IdentityAccess
from nora.app.api import live_changes
from nora.conversation import DirectChangeAudience
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import CHANGES_CHANNEL, Change, ChangeKind, decode_change, line_change
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, Verdict
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.infra.sql.changes import ChangeListener, listen_dsn, publish
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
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


async def test_a_person_merged_since_is_told_of_lines_under_both_ids(live: Live) -> None:
    before = Persons({**live.scenario.persons.by_person,
                      FORMER: PersonRef(FORMER, "Fixture before")}, {})
    _, ada = await live.stream(OTHER)  # the merge is already known to the person's access

    await _line(live.scenario, FORMER, "Generated words before the merge", persons=before)
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    await _line(live.scenario, OTHER, "Generated words after the merge")
    assert await asyncio.wait_for(ada.get(), 15) == MESSAGES_FRAME
    assert await _texts(live.scenario, OTHER) == [
        "Generated words after the merge", "Generated words before the merge"]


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


async def test_the_notice_logs_and_the_unanswered_case_name_no_person_room_line_or_text(
    live: Live, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    task, ada = await live.stream(OTHER)
    await _line(live.scenario, OTHER, "Generated secret words")
    frame = await asyncio.wait_for(ada.get(), 15)
    live.access.explodes = True
    await asyncio.wait_for(task, 15)

    assert json.loads(frame.removeprefix(b"data: ")) == {
        "contract": "graph", "collection": "messages", "kind": "content_changed"}
    heard = " ".join(r.getMessage() for r in caplog.records)
    for secret in (OTHER, PERSON, FORMER, ROOM, UNIT, "Generated secret words"):
        assert secret.encode() not in frame
        assert secret not in heard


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
    from nora.documents import DocumentChangeAudience

    direct, unit = _Access.__new__(_Access), (lambda: UNIT)
    both = live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                        authority=None, direct_access=direct, primary_unit=unit)  # type: ignore[arg-type]
    audiences = both.hub.audiences
    assert isinstance(audiences[ContractName.DOCUMENTS], DocumentChangeAudience)
    assert isinstance(audiences[ContractName.GRAPH], DirectChangeAudience)
    alone = live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                         authority=None)  # type: ignore[arg-type]
    assert set(alone.hub.audiences) == {ContractName.DOCUMENTS}
    with pytest.raises(ValueError):
        live_changes(database_url="postgresql+asyncpg://x/y", topology=None,  # type: ignore[arg-type]
                     authority=None, direct_access=direct)  # type: ignore[arg-type]


async def test_the_contract_document_lists_the_graph_notice_beside_the_documents_one(
    live: Live,
) -> None:
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = {}

    async def _noop() -> None:
        return None

    add_changes_path(paths, schemas, ChangesRoute(hub=live.hub, start=_noop, stop=_noop))

    listed = paths["/v1/changes"]["get"]["responses"]["200"]["content"]["text/event-stream"]
    assert [part["$ref"] for part in listed["schema"]["anyOf"]] == [
        "#/components/schemas/changes.notice", "#/components/schemas/changes.line_notice"]
    assert schemas["changes.line_notice"]["properties"]["collection"]["const"] == "messages"
    assert schemas["changes.notice"]["properties"]["collection"]["enum"] == [
        "documents", "revisions"]

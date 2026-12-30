"""Change notices on real Postgres: what each document write publishes inside its own transaction,
through the v1 operations and through Nora's document tools; what a refused, repeated or rolled
back write publishes (nothing); and how the one listening connection fails and recovers.

Nothing waits on time: a test that expects silence publishes a marker after the write and reads
up to it, because Postgres delivers notices in commit order.
"""

from __future__ import annotations

import asyncio
import functools
import gc
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.app.api import build_public_door, public_operations
from nora.app.documents_service import DocumentService
from nora.documents import DocumentChangeAudience
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.authentication import PersonSession
from nora.domain.changes import CHANGES_CHANNEL, Change, ChangeKind
from nora.domain.documents import WRITTEN_COLLECTIONS, RevisionIn, document_change
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.changes import LISTENER_NAME, ChangeListener, publish
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine, listen_dsn
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, named_viewable_rooms
from nora.testing import FakeMediaObjectStore
from nora.testing.documents import FakeDocumentReaders
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub, ChangeTimings
from nora.web.v1.changes import ChangeStream, notice_frame
from tests.fakes import answering
from tests.web.document_readers import managed_readers

CONTENT = ChangeKind.CONTENT_CHANGED

pytestmark = pytest.mark.integration

# The streams keep the loop's own time here; a 50 ms grid keeps each test short.
TIMINGS = ChangeTimings(keepalive=10.0, decide=0.05, check=60.0, check_timeout=30.0, life=600.0,
                        per_person=3, total=5, slow_bound=2)
ROOM_A = ("signal", "room-a")  # names alice
ROOM_B = ("signal", "room-b")  # names bob only
ROOM_OPEN = ("signal", "room-open")  # open to anyone, so it names nobody
TOKEN = "synthetic-live-change-pg-token"  # noqa: S105 — synthetic test fixture
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
MARKER = document_change(("marker", "end"), ("documents",))  # a room that names nobody
DOCS = ("documents",)


def _spec(title: str) -> dict[str, Any]:
    return {"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": [
        {"type": "Section", "props": {"title": title},
         "children": [{"type": "Markdown", "props": {"text": f"body of {title}"}}]},
    ]}}


def _rev(title: str) -> RevisionIn:
    return RevisionIn(title=title, spec=_spec(title), text=title, sha256="a" * 64, media=(),
                      written_by="tag:1")


class OftenChecked(ChangeTimings):
    """Checks a fraction of a second apart, each with far longer to be answered: a stream whose
    check is late ends, and a busy machine stalls longer than such a test can wait between two."""

    def __post_init__(self) -> None:
        """Skip Nora's own rules: they refuse an answer that may come after the next check."""


class _Heard:
    """The listener's receiver: keeps what it hears in order and passes it on to the hub."""

    def __init__(self, hub: ChangeHub) -> None:
        self.hub = hub
        self.changes: asyncio.Queue[Change | str] = asyncio.Queue()
        self.states: asyncio.Queue[bool] = asyncio.Queue()

    def received(self, change: Change) -> None:
        self.changes.put_nowait(change)
        self.hub.received(change)

    def missed(self) -> None:
        self.changes.put_nowait("missed")
        self.hub.missed()

    def listening(self, on: bool) -> None:
        self.states.put_nowait(on)
        self.hub.listening(on)

    async def state(self) -> bool:
        return await asyncio.wait_for(self.states.get(), 60)


@dataclass
class Live:
    url: str
    engine: Any
    store: SqlDocumentStore
    hub: ChangeHub
    heard: _Heard
    listener: ChangeListener
    named: Any
    access: dict[str, Any] = field(default_factory=dict)

    async def until_marker(self) -> list[Change | str]:
        """Everything heard before a marker published now; Postgres keeps commit order."""
        async with self.engine.begin() as conn:
            await publish(conn, MARKER)
        seen: list[Change | str] = []
        while (item := await asyncio.wait_for(self.heard.changes.get(), 60)) != MARKER:
            seen.append(item)
        return seen


async def _access() -> dict[str, Any]:
    scopes = {room: Scope(ScopeKind.ROOM, room_scope_id(*room))
              for room in (ROOM_A, ROOM_B, ROOM_OPEN)}
    topology = FakeTopologySource(
        rooms={scope.id: ("family", room == ROOM_OPEN) for room, scope in scopes.items()},
        units={"family"},
    )
    bindings, statements = FakeBindingStore(), FakeStatementRecord()
    authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
    for person in ("alice", "bob"):
        await bindings.register(
            person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=person.title()),
            account=ManagedAccount(
                account_id=f"acct-{person}", person_id=person, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person}")}),
                state=AccountState.BOUND,
            ),
        )
    assert (await statements.change(add=tuple(
        Statement(Identity(person), Action.VIEW,
                  ResourceAddress(ResourceKind.GROUP_ROOM, f"{room[0]}/{room[1]}"),
                  Effect.ALLOW, authored())
        for person, room in (("alice", ROOM_A), ("bob", ROOM_B))
    ), operation_id="seed")).status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    named = functools.partial(named_viewable_rooms, topology=topology, authority=authority)
    assert await named("alice") == frozenset({ROOM_A})
    return {"named": named, "topology": topology, "authority": authority, "bindings": bindings}


async def _start(url: str, dsn: str | None = None, **listener: Any) -> Live:
    access = await _access()
    named = access["named"]
    hub = ChangeHub({ContractName.FILES: DocumentChangeAudience(named)}, TIMINGS)
    heard = _Heard(hub)
    settings = {"health_interval": 0.2, "health_timeout": 30.0, "backoff": (0.05,), **listener}
    changes = ChangeListener(dsn or listen_dsn(url), heard, **settings)
    engine = create_sql_engine(url)
    await changes.start()
    assert await heard.state() is True
    return Live(url, engine, SqlDocumentStore(engine), hub, heard, changes, named, access)


@pytest.fixture
async def live(clean_pg_url: str) -> AsyncIterator[Live]:
    state = await _start(clean_pg_url)
    try:
        yield state
    finally:
        await state.hub.shutdown()
        await state.listener.close()
        await state.engine.dispose()


def _caller(person: str) -> Caller:
    return Caller(kind=CallerKind.PERSON, person_id=person, session_id=f"sess-{person}")


async def _stream(live: Live, person: str, *, stall: asyncio.Event | None = None,
                  sent: asyncio.Queue[bytes] | None = None,
                  ) -> tuple[ChangeStream, asyncio.Task[None], list[bytes]]:
    caller = _caller(person)
    stream = await live.hub.open(caller, lambda: caller)
    assert stream is not None
    frames: list[bytes] = []

    async def write(frame: bytes) -> None:
        if stall is not None:
            await stall.wait()
        frames.append(frame)
        if sent is not None:
            sent.put_nowait(frame)

    return stream, asyncio.get_running_loop().create_task(stream.run(write)), frames


def _reopens(live: Live) -> None:
    stream = live.hub.claim(_caller("alice"), lambda: None)
    assert stream is not None
    live.hub.release(stream)


async def _create(live: Live, room: tuple[str, str] = ROOM_A, title: str = "Plan") -> UUID:
    document_id = uuid4()
    await live.store.create(document_id=document_id, platform=room[0], conversation_id=room[1],
                            created_by="alice", revision=_rev(title))
    return document_id


async def _v1(live: Live, aiohttp_client: Any) -> Any:
    """The v1 operations route on the public door, with alice signed in."""
    sessions = FakeSessionAuthority()
    sessions.mint(TOKEN, PersonSession(
        session_id="sess-alice", external_id="alice", authenticated_at=NOW,
        expires_at=NOW + timedelta(days=1), methods=("code",),
    ))
    a = live.access
    door = build_public_door(
        routes=(), metrics=Metrics(), bindings=a["bindings"], sessions=sessions,
        operations=public_operations(
            documents=live.store, topology=a["topology"], authority=a["authority"],
            document_readers=managed_readers(
                (ROOM_A, ROOM_B), bindings=a["bindings"], topology=a["topology"],
                authority=a["authority"], unit="family")),
    )
    return await aiohttp_client(door)


async def _submit(client: Any, body: dict[str, Any]) -> str:
    resp = await client.post("/v1/files/operations", json={"id": str(uuid4()), **body},
                             headers={"Authorization": f"Bearer {TOKEN}"})
    return str((await resp.json())["outcome"])


async def test_each_operation_publishes_exactly_its_collections_and_a_read_after_has_it(
    live: Live, aiohttp_client: Any,
) -> None:
    client = await _v1(live, aiohttp_client)
    sent: asyncio.Queue[bytes] = asyncio.Queue()
    _, task, _ = await _stream(live, "alice", sent=sent)

    async def told() -> bytes:
        return await asyncio.wait_for(sent.get(), 60)

    both = b"".join(notice_frame(ContractName.FILES, c, CONTENT) for c in WRITTEN_COLLECTIONS)
    document_id = await _create(live)
    assert await told() == both
    revised = await live.store.add_revision(document_id=document_id, base_revision=1,
                                            revision=_rev("Plan v2"))
    assert revised.status == "ok"
    assert await told() == both
    assert await live.until_marker() == [document_change(ROOM_A, WRITTEN_COLLECTIONS)] * 2
    steps = [("archive", None, DOCS, "archived"), ("restore", None, DOCS, "active"),
             ("restore", 1, WRITTEN_COLLECTIONS, "active"), ("delete", None, WRITTEN_COLLECTIONS,
                                                             "deleted")]
    for kind, revision, collections, state in steps:
        current = await live.store.get(document_id=document_id)
        assert current is not None
        body = {"kind": kind, "subject": str(document_id),
                "observed_revision": current.summary.revision}
        outcome = await _submit(client, body if revision is None else {**body, "revision": 1})
        assert outcome == "complete", kind
        heard = await asyncio.wait_for(live.heard.changes.get(), 60)
        assert heard == document_change(ROOM_A, collections)
        assert await told() == b"".join(
            notice_frame(ContractName.FILES, c, CONTENT) for c in collections)
        after = await live.store.get(document_id=document_id)  # a read after the notice
        assert after is not None and after.summary.state == state
    assert await live.until_marker() == []
    assert sent.empty() and not task.done()


class _NoTranscript:
    async def recent(self, **_kw: Any) -> list[Any]:
        return []

    async def media_rows(self, *_a: Any, **_kw: Any) -> list[Any]:
        return []


async def test_noras_document_tools_publish_through_the_same_store(live: Live) -> None:
    async def rooms_of(person: str) -> frozenset[tuple[str, str]]:
        rooms = await live.named(person)
        assert isinstance(rooms, frozenset)
        return rooms

    tools = DocumentService(
        store=live.store, records=_NoTranscript(),  # type: ignore[arg-type]
        media=FakeMediaObjectStore(), media_window=0,
        room_ids=lambda _p, cid: frozenset({cid}), is_person=answering(lambda p: p == "alice"),
        readers=FakeDocumentReaders(rooms_of),
    )
    made = await tools.publish(platform=ROOM_A[0], conversation_id=ROOM_A[1], person_id="alice",
                               raw=_spec("Trip"), written_by="tag:1")
    assert made.status == "ok" and made.document_id is not None
    revised = await tools.publish(platform=ROOM_A[0], conversation_id=ROOM_A[1],
                                  person_id="alice", raw=_spec("Trip v2"), written_by="tag:2",
                                  document_id=made.document_id, base_revision=1)
    assert revised.status == "ok"
    heard = [document_change(ROOM_A, WRITTEN_COLLECTIONS)] * 2
    for state, touched in (("archived", DOCS), ("active", DOCS), ("deleted", WRITTEN_COLLECTIONS),
                           ("active", WRITTEN_COLLECTIONS)):
        result = await tools.set_state(platform=ROOM_A[0], conversation_id=ROOM_A[1],
                                       person_id="alice", document_id=made.document_id,
                                       state=state)
        assert result.status == "ok"
        heard.append(document_change(ROOM_A, touched))
    assert await live.until_marker() == heard


async def test_a_refused_repeated_rolled_back_or_unchanged_write_publishes_nothing(
    live: Live, aiohttp_client: Any,
) -> None:
    client = await _v1(live, aiohttp_client)
    document_id = await _create(live)
    assert len(await live.until_marker()) == 1
    once = {"id": str(uuid4()), "kind": "archive", "subject": str(document_id),
            "observed_revision": 1}
    assert await _submit(client, once) == "complete"
    assert await live.until_marker() == [document_change(ROOM_A, DOCS)]
    # The same operation again, an archive of the archived, a stale base, an unknown document.
    assert await _submit(client, once) == "complete"
    assert await _submit(client, {**once, "id": str(uuid4())}) == "complete"  # already so
    assert await _submit(client, {**once, "id": str(uuid4()), "observed_revision": 7}) \
        == "rejected"
    assert await _submit(client, {**once, "id": str(uuid4()), "subject": str(uuid4())}) \
        == "rejected"
    assert await live.store.add_revision(document_id=document_id, base_revision=1,
                                         revision=_rev("x")) is not None  # refused: not active
    assert await live.store.set_state(document_id=document_id, state="archived", set_by="alice")
    await live.store.set_state(document_id=document_id, state="deleted", set_by="alice")
    assert await live.until_marker() == [document_change(ROOM_A, WRITTEN_COLLECTIONS)]
    assert await live.store.set_state(document_id=document_id, state="deleted", set_by="alice")

    fail = {"armed": True}

    @sa.event.listens_for(live.engine.sync_engine, "after_cursor_execute")
    def _mark_document_write(conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement.startswith("INSERT INTO documents "):
            conn.info["document_write"] = True

    @sa.event.listens_for(live.engine.sync_engine, "commit")
    def _refuse_commit(conn: Any) -> None:  # only the document write's own commit fails
        if conn.info.pop("document_write", False) and fail.pop("armed", False):
            raise RuntimeError("synthetic commit failure")

    with pytest.raises(RuntimeError):
        await _create(live, title="never")
    assert await live.until_marker() == []
    async with live.engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT count(*) FROM documents")) == 1


async def test_a_change_in_a_room_that_names_nobody_reaches_no_stream_even_its_maker(
    live: Live,
) -> None:
    mine, theirs = await _create(live, ROOM_A), await _create(live, ROOM_B)
    await live.until_marker()  # a late notice of these two would add a revisions frame
    alice_sent: asyncio.Queue[bytes] = asyncio.Queue()
    bob_sent: asyncio.Queue[bytes] = asyncio.Queue()
    await _stream(live, "alice", sent=alice_sent)
    await _stream(live, "bob", sent=bob_sent)
    await _create(live, ROOM_OPEN)  # alice made it, and the room is open to anyone
    for document_id, by in ((mine, "alice"), (theirs, "bob")):  # the positive controls
        await live.store.change_state(document_id=document_id, state="archived", set_by=by)
    # A notice of the open room's document would add a revisions frame, merged or before.
    documents_only = notice_frame(ContractName.FILES, "documents", CONTENT)
    assert await asyncio.wait_for(alice_sent.get(), 60) == documents_only
    assert await asyncio.wait_for(bob_sent.get(), 60) == documents_only


async def test_a_stalled_client_blocks_no_write_and_no_one_else_and_holds_no_pool_connection(
    live: Live,
) -> None:
    stall = asyncio.Event()
    sent: asyncio.Queue[bytes] = asyncio.Queue()
    _, stalled, _ = await _stream(live, "alice", stall=stall)
    _, flowing, _ = await _stream(live, "alice", sent=sent)
    _, _, _ = await _stream(live, "bob")
    both = b"".join(notice_frame(ContractName.FILES, c, CONTENT) for c in WRITTEN_COLLECTIONS)
    # The stalled send takes what waits with it, one notice or more, so how many writes pass
    # the bound is not fixed.
    async with asyncio.timeout(120):
        while not stalled.done():
            await asyncio.wait_for(_create(live), 60)  # the write completes
            assert await asyncio.wait_for(sent.get(), 60) == both  # and the other stream is told
            assert live.engine.pool.checkedout() == 0
    stalled.result()
    assert not flowing.done()
    raw = await asyncpg.connect(listen_dsn(live.url))
    try:
        backends = await raw.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
            " AND backend_type = 'client backend' AND pid <> pg_backend_pid()")
    finally:
        await raw.close()
    assert backends == live.engine.pool.checkedin() + 1  # the pool's idle ones and the listener


async def _listener_pid(live: Live) -> int:
    async with live.engine.connect() as conn:
        pid = await conn.scalar(sa.text(
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database()"
            " AND application_name = :name"), {"name": LISTENER_NAME})
    assert isinstance(pid, int)
    return pid


async def test_a_dropped_listener_closes_every_stream_refuses_new_ones_and_recovers(
    live: Live,
) -> None:
    _, task, _ = await _stream(live, "alice")
    pid = await _listener_pid(live)
    async with live.engine.connect() as conn:
        await conn.execute(sa.text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    assert await live.heard.state() is False
    await asyncio.wait_for(task, 60)
    assert await live.hub.open(_caller("alice"), lambda: None) is None
    assert await live.heard.state() is True
    _reopens(live)


@pytest.mark.parametrize("payload", ["not json", json.dumps({"contract": "files"})])
async def test_an_unreadable_payload_closes_the_streams_and_listening_goes_on(
    live: Live, payload: str,
) -> None:
    _, task, _ = await _stream(live, "alice")
    async with live.engine.begin() as conn:
        await conn.execute(sa.text("SELECT pg_notify(:c, :p)"),
                           {"c": CHANGES_CHANNEL, "p": payload})
    assert await live.until_marker() == ["missed"]
    await asyncio.wait_for(task, 60)
    _reopens(live)


async def test_a_room_too_long_to_name_never_fails_the_write_and_closes_the_streams(
    live: Live,
) -> None:
    _, task, _ = await _stream(live, "alice")
    long_room = ("signal", "中" * 2700)  # 8,100 bytes once encoded; fewer characters than 8,000
    document_id = await _create(live, long_room)
    assert await live.store.get(document_id=document_id) is not None
    assert await live.until_marker() == ["missed"]
    await asyncio.wait_for(task, 60)


class _Proxy:
    """A TCP relay to Postgres whose open connections can be made to go silent."""

    def __init__(self, host: str, port: int) -> None:
        self.target = (host, port)
        self.pipes: list[tuple[asyncio.StreamWriter, asyncio.StreamWriter]] = []
        self.silent: set[int] = set()
        self.server: asyncio.Server | None = None

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._relay, "127.0.0.1", 0)
        return int(self.server.sockets[0].getsockname()[1])

    def silence(self) -> None:
        self.silent = set(range(len(self.pipes)))

    async def _relay(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection(*self.target)
        index = len(self.pipes)
        self.pipes.append((writer, up_writer))

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            while data := await src.read(65536):
                if index not in self.silent:
                    dst.write(data)
                    await dst.drain()

        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer),
                             return_exceptions=True)

    async def close(self) -> None:
        for down, up in self.pipes:
            down.close()
            up.close()
        if self.server is not None:
            self.server.close()


async def test_a_silent_listener_counts_as_lost_and_recovers_by_itself(clean_pg_url: str) -> None:
    url = make_url(listen_dsn(clean_pg_url))
    proxy = _Proxy(url.host or "127.0.0.1", url.port or 5432)
    port = await proxy.start()
    dsn = url.set(port=port).render_as_string(hide_password=False)
    state = await _start(clean_pg_url, dsn, health_interval=0.1)
    try:
        _, task, _ = await _stream(state, "alice")
        state.listener._health_timeout = 0.3
        proxy.silence()
        assert await state.heard.state() is False
        state.listener._health_timeout = 30.0
        await asyncio.wait_for(task, 60)
        assert await state.heard.state() is True
        await _create(state)
        assert await state.until_marker() == [document_change(ROOM_A, WRITTEN_COLLECTIONS)]
    finally:
        await state.hub.shutdown()
        await state.listener.close()
        await state.engine.dispose()
        await proxy.close()


async def test_closing_leaves_no_listening_connection_and_no_task(live: Live) -> None:
    streams = [await _stream(live, person) for person in ("alice", "bob")]
    before = await _listener_pid(live)
    gc.disable()  # collecting a forgotten connection would close it, and hide it
    try:
        await live.hub.shutdown()
        await live.listener.close()
        assert all(task.done() for _, task, _ in streams)
        assert not [t for t in asyncio.all_tasks() if "ChangeListener" in repr(t.get_coro())
                    or "ChangeStream" in repr(t.get_coro())]
        still = 1
        async with asyncio.timeout(60):  # the server lists a closed connection for a moment
            while still:
                async with live.engine.connect() as conn:
                    still = await conn.scalar(sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"), {"pid": before})
    finally:
        gc.enable()

"""Live change notices on the real public door, with real Postgres, Kratos sessions and Keto.

A person is told only of changes in rooms that name them, even for a document they made in another.
A read after a notice has the change; an ended session or Keto stopping closes the stream at the
next fixed check; closing the door leaves no stream task and no listening connection.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import build_public_door, live_changes, public_routes
from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.documents import RevisionIn
from nora.domain.managed import OutcomeStatus, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import Conversation
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.sql.changes import LISTENER_NAME
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import KratosSessionAuthority, KratosSessionOpener, managed_services
from nora.policy import Policy
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.test_live_changes_pg import OftenChecked
from tests.integration.managed_ory import _docker, ory_stack
from tests.integration.test_presence_positions_ory import _register_person
from tests.web.document_readers import managed_readers

pytestmark = pytest.mark.integration

ROOM_A = ("signal", "room-live-a")  # names alice
ROOM_B = ("signal", "room-live-b")  # names bob
ROOM_OPEN = ("signal", "room-live-open")  # open to anyone
ROOM_LEFT = ("signal", "room-live-left")  # alice was named, then left
TIMINGS = OftenChecked(keepalive=1.0, decide=0.25, check=2.0, check_timeout=15.0, life=120.0,
                       per_person=2, total=8, slow_bound=16)


def _addr(room: tuple[str, str]) -> ResourceAddress:
    return ResourceAddress(ResourceKind.GROUP_ROOM, f"{room[0]}/{room[1]}")


def _statement(who: Any, room: tuple[str, str]) -> Statement:
    return Statement(who, Action.VIEW, _addr(room), Effect.ALLOW, authored())


def _rev(title: str) -> RevisionIn:
    spec = {"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": [
        {"type": "Section", "props": {"title": title},
         "children": [{"type": "Markdown", "props": {"text": title}}]}]}}
    return RevisionIn(title=title, spec=spec, text=title, sha256="c" * 64, media=(),
                      written_by="tag:1")


class _Stream:
    """One open `GET /v1/changes`, read frame by frame."""

    def __init__(self, resp: aiohttp.ClientResponse) -> None:
        self.resp = resp

    async def next_data(self) -> set[str]:
        """The collections of the next frames that carry data, skipping keep-alives."""
        while True:
            frame = await asyncio.wait_for(self.resp.content.readuntil(b"\n\n"), 15)
            if frame.startswith(b"data: "):
                chunk = frame + await self._rest()
                return {line.split('"collection":"')[1].split('"')[0]
                        for line in chunk.decode().splitlines() if line.startswith("data: ")}

    async def _rest(self) -> bytes:
        await asyncio.sleep(0)
        return self.resp.content.read_nowait()

    async def ends(self) -> bytes:
        return await asyncio.wait_for(self.resp.content.read(), 15)


async def _seed(services: Any, http: aiohttp.ClientSession, stack: Any
                ) -> dict[str, tuple[str, str]]:
    tokens: dict[str, tuple[str, str]] = {}
    opener = KratosSessionOpener(public=KratosPublicClient(http, stack.kratos_public),
                                 admin=KratosClient(http, stack.kratos_admin))
    for person in ("alice", "bob"):
        await _register_person(services.bindings, services.registry, FakeSessionAuthority(),
                               person_id=person, display_name=person.title(),
                               life360_member=None)
        outcome, opened = await opener.open_session(external_id=person)
        assert outcome.status is OutcomeStatus.COMPLETE and opened is not None
        tokens[person] = (opened.token, opened.session.session_id)
    for person, room in (("alice", ROOM_A), ("alice", ROOM_LEFT), ("alice", ROOM_OPEN),
                         ("bob", ROOM_B)):
        await services.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, room_scope_id(*room)), member=True,
            source="seed")
    left = _statement(Identity("alice"), ROOM_LEFT)
    assert (await services.statements.change(add=(
        _statement(Identity("alice"), ROOM_A), _statement(Identity("bob"), ROOM_B), left,
        _statement(ANYONE, ROOM_OPEN),
    ), operation_id="op-seed-live")).status is OutcomeStatus.COMPLETE
    assert (await services.statements.change(release=(left,), operation_id="op-alice-left")
            ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    return tokens


async def test_live_changes_against_kratos_keto_and_postgres(clean_pg_url: str) -> None:
    engine = create_sql_engine(clean_pg_url)
    store = SqlDocumentStore(engine)
    policy = Policy(conversations=tuple(
        Conversation(platform=room[0], ids=frozenset({room[1]}), persons=None, unit="family",
                     primary_id=room[1])
        for room in (ROOM_A, ROOM_B, ROOM_OPEN, ROOM_LEFT)
    ))
    try:
        with ory_stack() as stack:
            async with aiohttp.ClientSession() as http:
                services = managed_services(
                    managed=ManagedOryConfig(
                        kratos_admin_url=stack.kratos_admin, kratos_public_url=stack.kratos_public,
                        keto_read_url=stack.keto_read, keto_write_url=stack.keto_write),
                    session=http, policy=policy, engine=engine, credentials={},
                )
                tokens = await _seed(services, http, stack)
                sessions = KratosSessionAuthority(
                    public=KratosPublicClient(http, stack.kratos_public),
                    admin=KratosClient(http, stack.kratos_admin))
                door = build_public_door(
                    routes=public_routes(bindings=services.bindings, sessions=sessions,
                                         documents=store, topology=services.topology,
                                         document_readers=managed_readers(
                                             bindings=services.bindings, topology=services.topology,
                                             authority=services.authority, policy=policy),
                                         authority=services.authority),
                    metrics=Metrics(), bindings=services.bindings, sessions=sessions,
                    changes=live_changes(database_url=clean_pg_url, topology=services.topology,
                                         authority=services.authority, timings=TIMINGS),
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _journey(http, base, store, sessions, tokens, stop_keto=lambda: _docker(
                        "stop", stack.containers[0]), engine=engine)
                finally:
                    await runner.cleanup()
                assert not [t for t in asyncio.all_tasks() if "ChangeStream" in repr(t.get_coro())
                            or "ChangeListener" in repr(t.get_coro())]
                listening = 1
                async with asyncio.timeout(10):  # the server lists a closed one for a moment
                    while listening:
                        async with engine.connect() as conn:
                            listening = await conn.scalar(sa.text(
                                "SELECT count(*) FROM pg_stat_activity WHERE "
                                "application_name = :name AND datname = current_database()"),
                                {"name": LISTENER_NAME})
    finally:
        await engine.dispose()


async def _journey(http: aiohttp.ClientSession, base: str, store: SqlDocumentStore,
                   sessions: KratosSessionAuthority, tokens: dict[str, tuple[str, str]], *,
                   stop_keto: Callable[[], Any], engine: AsyncEngine) -> None:
    def auth(person: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {tokens[person][0]}"}

    async def open_stream(person: str) -> _Stream:
        resp = await http.get(f"{base}/v1/changes", headers=auth(person))
        assert resp.status == 200
        return _Stream(resp)

    async def create(room: tuple[str, str], maker: str, title: str) -> UUID:
        document_id = uuid4()
        await store.create(document_id=document_id, platform=room[0], conversation_id=room[1],
                           created_by=maker, revision=_rev(title))
        return document_id

    alice, bob = await open_stream("alice"), await open_stream("bob")
    a_doc = await create(ROOM_A, "alice", "Alice's plan")
    assert await alice.next_data() == {"documents", "revisions"}
    async with http.get(f"{base}/v1/files/documents", headers=auth("alice")) as resp:
        ids = [item["id"] for item in (await resp.json())["payload"]["items"]]
    assert str(a_doc) in ids  # the read after the notice has the change
    b_doc = await create(ROOM_B, "bob", "Bob's plan")
    assert await bob.next_data() == {"documents", "revisions"}

    for room in (ROOM_OPEN, ROOM_LEFT):  # alice made both, and neither room names her
        await create(room, "alice", "made but not told")
    # Each marker touches documents only, so a leaked create shows as revisions, merged or not.
    await store.change_state(document_id=a_doc, state="archived", set_by="alice")
    await store.change_state(document_id=b_doc, state="archived", set_by="bob")
    assert await alice.next_data() == {"documents"}
    assert await bob.next_data() == {"documents"}

    async with http.delete(f"{base}/v1/changes", headers=auth("bob")) as resp:
        assert resp.status == 405
    async with http.get(f"{base}/v1/changes?x=1", headers=auth("bob")) as resp:
        assert resp.status == 400

    ended = await sessions.end_session(external_id="alice", session_id=tokens["alice"][1])
    assert ended.status is OutcomeStatus.COMPLETE  # the session ends in Kratos itself
    await create(ROOM_A, "alice", "after the session ended")
    assert b"data:" not in await alice.ends()  # one interval closes it, and nothing is sent

    stop_keto()  # nobody asks it
    await store.change_state(document_id=b_doc, state="active", set_by="bob")
    assert await bob.next_data() == {"documents"}
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE access_statement RENAME TO access_statement_away"))
    assert b"data:" not in await bob.ends()  # access unread closes it at the next fixed check

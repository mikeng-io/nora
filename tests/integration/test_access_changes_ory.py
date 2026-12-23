"""Access changed on the real public door, with real Postgres, Kratos sessions and Keto.

Every way a room stops naming a person falls under the documents read's one rule: each sends one
access changed per collection at the next fixed check, a gained room sends content changed, and a
suspended person's stream closes with nothing sent. A read after the notice shows the new state.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import aiohttp
import pytest

from nora.app.api import build_public_door, live_changes, public_routes
from nora.config_identity import ManagedOryConfig
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Statement,
    authored,
    derived_from,
)
from nora.domain.api import Caller
from nora.domain.managed import OutcomeStatus, PersonLifecycle
from nora.domain.resource_registry import Conversation
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import (
    KratosSessionAuthority,
    KratosSessionOpener,
    identify_person_token,
    managed_services,
)
from nora.policy import Policy
from nora.testing.session_authority import FakeSessionAuthority
from nora.web.v1 import ChangeTimings
from tests.integration.managed_ory import ory_stack
from tests.integration.test_live_changes_ory import _addr, _rev
from tests.integration.test_presence_positions_ory import _register_person

pytestmark = pytest.mark.integration

RETRACTED = ("signal", "room-access-retracted")
DENIED = ("signal", "room-access-denied")
ROSTER = ("signal", "room-access-roster")
OPENED = ("signal", "room-access-opened")
REMOVED = ("signal", "room-access-removed")
GAINED = ("signal", "room-access-gained")
KEPT = ("signal", "room-access-kept")
ROOMS = (RETRACTED, DENIED, ROSTER, OPENED, REMOVED, GAINED, KEPT)
TIMINGS = ChangeTimings(keepalive=1.0, decide=0.25, check=2.0, check_timeout=1.5, life=120.0,
                        per_person=2, total=8, slow_bound=16)
# A change can land just after a check asked, so it is found by the one after; never later.
FOUND_WITHIN = 2 * TIMINGS.check + TIMINGS.check_timeout + 1.0
ACCESS = [("documents", "access_changed"), ("revisions", "access_changed")]
CONTENT = [("documents", "content_changed"), ("revisions", "content_changed")]


def _policy(rooms: tuple[tuple[str, str], ...]) -> Policy:
    return Policy(conversations=tuple(
        Conversation(platform=room[0], ids=frozenset({room[1]}), persons=None, unit="family")
        for room in rooms))


def _label(_platform: str, conversation_id: str) -> str:
    return f"label of {conversation_id}"


def _allow(who: Any, room: tuple[str, str], source: Any = None) -> Statement:
    return Statement(who, Action.VIEW, _addr(room), Effect.ALLOW, source or authored())


SEEDED = (
    *(_allow(Identity("alice"), room) for room in (RETRACTED, DENIED, OPENED, REMOVED, KEPT)),
    _allow(Identity("alice"), ROSTER, derived_from("signal")),  # as a roster sync holds it
    *(_allow(Identity("bob"), room) for room in (KEPT, GAINED)),
)


class _Notices:
    """One open `GET /v1/changes`, read notice batch by notice batch."""

    def __init__(self, resp: aiohttp.ClientResponse) -> None:
        self.resp = resp

    async def next(self) -> list[tuple[str, str]]:
        """The (collection, kind) of the next frames that carry data, skipping keep-alives."""
        async with asyncio.timeout(15):  # one bound for all, or keep-alives would renew it
            while True:
                frame = await self.resp.content.readuntil(b"\n\n")
                if frame.startswith(b"data: "):
                    await asyncio.sleep(0)
                    chunk = (frame + self.resp.content.read_nowait()).decode()
                    bodies = [json.loads(line[len("data: "):]) for line in chunk.splitlines()
                              if line.startswith("data: ")]
                    return sorted((body["collection"], body["kind"]) for body in bodies)

    async def ends(self) -> bytes:
        return await asyncio.wait_for(self.resp.content.read(), 15)


class _Counted:
    """Counts each call of the public coroutine methods of the classes it wraps, by name."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: Counter[str] = Counter()
        self.tuples = 0
        self._patch = monkeypatch

    def wrap(self, owner: str, target: Any) -> None:
        cls = type(target)
        for name, method in inspect.getmembers(cls, inspect.iscoroutinefunction):
            if not name.startswith("_"):
                self._patch.setattr(cls, name, self._counting(f"{owner}.{name}", method))

    def _counting(self, key: str, method: Callable[..., Awaitable[Any]]) -> Any:
        @functools.wraps(method)
        async def counted(*args: Any, **kwargs: Any) -> Any:
            self.calls[key] += 1
            if key == "keto.batch_check":
                self.tuples += len(args[1])  # (self, tuples)
            return await method(*args, **kwargs)
        return counted


async def test_every_way_a_room_stops_naming_a_person_is_one_access_changed(
    clean_pg_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    store = SqlDocumentStore(engine)
    try:
        with ory_stack() as stack:
            async with aiohttp.ClientSession() as http:
                services = managed_services(
                    managed=ManagedOryConfig(
                        kratos_admin_url=stack.kratos_admin, kratos_public_url=stack.kratos_public,
                        keto_read_url=stack.keto_read, keto_write_url=stack.keto_write),
                    session=http, policy=_policy(ROOMS), engine=engine, credentials={},
                )
                public = KratosPublicClient(http, stack.kratos_public)
                sessions = KratosSessionAuthority(public=public,
                                                  admin=KratosClient(http, stack.kratos_admin))
                tokens = await _seed(services, http, stack)
                changes = live_changes(database_url=clean_pg_url, topology=services.topology,
                                       authority=services.authority, timings=TIMINGS)
                door = build_public_door(
                    routes=public_routes(bindings=services.bindings, sessions=sessions,
                                         documents=store, topology=services.topology,
                                         authority=services.authority, room_label=_label),
                    metrics=Metrics(), bindings=services.bindings, sessions=sessions,
                    changes=changes,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _journey(http, base, store, services, tokens)
                    counted = await _cost_of_one_check(changes.hub, services, public, sessions,
                                                       tokens["bob"][0], monkeypatch)
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()
    # One fixed check of one stream, measured against the real stores: the cost figures.
    assert counted.calls["kratos.whoami"] == 1
    assert counted.calls["keto.batch_check"] == 1
    # Own, anyone's and own block for each registered room, all in one request.
    assert counted.tuples == 3 * (len(ROOMS) - 1)  # REMOVED has left the registry by then
    print(f"\nONE FIXED CHECK: {dict(counted.calls)} keto_tuples={counted.tuples}")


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
    await _publish(services, add=SEEDED)
    return tokens


async def _publish(services: Any, *, add: tuple[Statement, ...] = (),
                   release: tuple[Statement, ...] = ()) -> None:
    assert (await services.statements.change(add=add, release=release,
                                             operation_id=f"op-{uuid4()}")
            ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE


async def _journey(http: aiohttp.ClientSession, base: str, store: SqlDocumentStore,
                   services: Any, tokens: dict[str, tuple[str, str]]) -> None:
    auth = {"Authorization": f"Bearer {tokens['alice'][0]}"}

    async def create(room: tuple[str, str], maker: str) -> str:
        document_id = uuid4()
        await store.create(document_id=document_id, platform=room[0], conversation_id=room[1],
                           created_by=maker, revision=_rev(f"{maker} in {room[1]}"))
        return str(document_id)

    async def rooms_read() -> dict[str, Any]:
        async with http.get(f"{base}/v1/files/documents", headers=auth) as resp:
            assert resp.status == 200
            return {item["id"]: item["room"] for item in (await resp.json())["payload"]["items"]}

    others = {room: await create(room, "bob") for room in ROOMS}
    own = await create(RETRACTED, "alice")
    resp = await http.get(f"{base}/v1/changes", headers=auth)  # open first, then read
    assert resp.status == 200
    alice = _Notices(resp)
    before = await rooms_read()
    assert before[own]["name"] == _label(*RETRACTED) and others[RETRACTED] in before  # the control

    async def found(cause: Callable[[], Awaitable[None]]) -> list[tuple[str, str]]:
        started = asyncio.get_running_loop().time()
        await cause()
        notices = await alice.next()
        assert asyncio.get_running_loop().time() - started < FOUND_WITHIN
        return notices

    async def retract() -> None:
        await _publish(services, release=(_allow(Identity("alice"), RETRACTED),))

    async def deny() -> None:
        await _publish(services, add=(Statement(Identity("alice"), Action.VIEW, _addr(DENIED),
                                                Effect.DENY, authored()),))

    async def roster_departure() -> None:
        await _publish(services, release=(_allow(Identity("alice"), ROSTER,
                                                 derived_from("signal")),))

    async def opened_to_anyone() -> None:
        await _publish(services, add=(_allow(ANYONE, OPENED),))

    async def gained() -> None:
        await _publish(services, add=(_allow(Identity("alice"), GAINED),))

    async def removed_from_registry() -> None:
        # The registry is read from the policy each time; the room is gone from it, as when
        # policy.toml drops it, while every statement and grant about it stays.
        services.topology._policy = _policy(tuple(r for r in ROOMS if r != REMOVED))

    assert await found(retract) == ACCESS
    after = await rooms_read()  # a read after the notice shows only the new state
    assert others[RETRACTED] not in after
    assert own in after and after[own] is None  # the maker still reads it, with no room
    assert await found(deny) == ACCESS
    assert await found(roster_departure) == ACCESS
    assert await found(opened_to_anyone) == ACCESS
    assert await found(gained) == CONTENT
    assert await found(removed_from_registry) == ACCESS
    final = await rooms_read()
    assert set(final) == {own, others[KEPT], others[GAINED]}

    await services.bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)
    await _publish(services, release=(_allow(Identity("alice"), KEPT),))  # a loss, unsent
    assert b"data:" not in await alice.ends()  # closed at the check, before anything is sent


async def _cost_of_one_check(hub: Any, services: Any, public: KratosPublicClient,
                             sessions: KratosSessionAuthority, token: str,
                             monkeypatch: pytest.MonkeyPatch) -> _Counted:
    """Run one stream's fixed check once, with each store's calls counted."""
    counted = _Counted(monkeypatch)
    counted.wrap("kratos", public)
    counted.wrap("bindings", services.bindings)
    counted.wrap("statements", services.statements)
    counted.wrap("keto", services.grants._client)

    async def reidentify() -> Caller | None:  # what the door asks, with the stream's token
        return await identify_person_token(token, bindings=services.bindings, sessions=sessions)

    caller = await reidentify()
    assert caller is not None and caller.person_id == "bob"
    stream = hub.claim(caller, reidentify)
    assert stream is not None
    counted.calls.clear()
    counted.tuples = 0
    try:
        assert await stream._session_holds()
        by = hub.clock.time() + hub.timings.check_timeout
        assert await stream._views(hub.audiences, by) is not None
    finally:
        await stream.stop()
        hub.release(stream)
    return counted

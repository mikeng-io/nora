"""What an ending of all of somebody's client sign-ins leaves behind in Postgres: a clean-up owed
to the issuer, tried until it is done, and a notice to their own pages."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web

from nora.config_identity import ManagedOryConfig
from nora.domain.authentication import Approval, ClientSignIn
from nora.domain.changes import CHANGES_CHANNEL, decode_change, management_notice
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    PersonLifecycle,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import connect_listener, create_sql_engine, listen_dsn
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people import managed_services
from nora.people.adapters.client_sign_in_endings import client_sign_ins_ended, membership_ended
from nora.people.app.client_sign_in_cleanup import YES_HELD_BACK, ClientSignInCleanup
from nora.policy import load_policy
from tests.unit.test_managed_admission import POLICY
from tests.web.test_client_sign_ins_v1 import HydraAnswers

ROOMS = tuple(Scope(ScopeKind.ROOM, f"signal/generated-room-{room}") for room in "ab")


@dataclass
class _Issuer:
    held: dict[str, list[ClientSignIn]] = field(default_factory=dict)
    down: bool = False
    unreadable: str | None = None
    refuses_ends: bool = False
    asked: list[str] = field(default_factory=list)
    apps_ended: list[tuple[str, str]] = field(default_factory=list)

    def approve(self, person: str, name: str, ended: int) -> None:
        self.held.setdefault(person, []).append(
            ClientSignIn(Approval(name, "a client", ended), datetime(2026, 12, 20, tzinfo=UTC)))

    def names(self, person: str) -> list[str]:
        return [item.approval.sign_in_id for item in self.held.get(person, [])]

    async def client_sign_ins(self, *, subject: str) -> tuple[Outcome, Any]:
        self.asked.append(subject)
        if self.down or subject == self.unreadable:
            return unavailable("down"), None
        return complete(), tuple(self.held.get(subject, ()))

    async def end_app(self, *, subject: str, client_id: str) -> Outcome:
        if self.down:
            return unavailable("down")
        self.apps_ended.append((subject, client_id))
        return complete()

    async def end_client_sign_in(self, *, sign_in_id: str) -> Outcome:
        self.asked.append(sign_in_id)
        if self.refuses_ends:
            return unavailable("down")
        for person, items in self.held.items():
            self.held[person] = [i for i in items if i.approval.sign_in_id != sign_in_id]
        return complete()


async def _register(store: BindingStore, person: str) -> None:
    await store.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person}")}),
            state=AccountState.BOUND))


@pytest.fixture
async def store(clean_pg_url: str) -> AsyncIterator[SqlBindingStore]:
    engine = create_sql_engine(clean_pg_url)
    store = SqlBindingStore(
        engine, sign_ins_ended=client_sign_ins_ended,
        membership_left=lambda conn, person, _scope: membership_ended(conn, person))
    for person in ("alice", "bob"):
        await _register(store, person)
    try:
        yield store
    finally:
        await engine.dispose()


async def test_the_issuer_is_cleared_of_what_was_ended_once_it_answers_and_of_nothing_newer(
    store: SqlBindingStore,
) -> None:
    issuer = _Issuer(down=True)
    cleanup = ClientSignInCleanup(store, issuer)  # type: ignore[arg-type]
    issuer.approve("alice", "old", 0)
    issuer.approve("bob", "bobs", 0)
    await store.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)
    await store.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.ACTIVE)
    issuer.approve("alice", "new", 1)

    assert await cleanup.reconcile() == ()
    assert len(await store.incomplete_operations()) == 1
    issuer.down = False
    assert len(await cleanup.reconcile()) == 1
    assert issuer.names("alice") == ["new"] and issuer.names("bob") == ["bobs"]
    assert await store.incomplete_operations() == ()


async def test_the_clean_up_stops_at_the_first_unanswered_call_and_nobody_blocks_the_rest(
    store: SqlBindingStore,
) -> None:
    issuer = _Issuer(down=True)
    cleanup = ClientSignInCleanup(store, issuer)  # type: ignore[arg-type]
    for name in ("one", "two"):
        issuer.approve("alice", name, 0)
    issuer.approve("bob", "bobs", 0)
    await store.end_client_sign_ins("alice")
    await store.end_client_sign_ins("bob")

    assert await cleanup.reconcile() == () and issuer.asked == ["alice"]
    issuer.down, issuer.unreadable, issuer.asked = False, "alice", []
    assert len(await cleanup.reconcile()) == 1 and issuer.asked == ["bob", "bobs", "alice"]
    issuer.unreadable, issuer.refuses_ends, issuer.asked = None, True, []
    assert await cleanup.reconcile() == () and issuer.asked == ["alice", "one"]
    issuer.refuses_ends = False
    assert len(await cleanup.reconcile()) == 1 and issuer.names("alice") == []


async def test_the_services_built_with_an_issuer_clear_it_on_their_own_pass(
    aiohttp_server: Any, tmp_path: Path, clean_pg_url: str,
) -> None:
    hydra = HydraAnswers()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", hydra.answer)
    admin = str((await aiohttp_server(app)).make_url("")).rstrip("/")
    (tmp_path / "policy.toml").write_text(POLICY)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as http:
            unused = "http://127.0.0.1:9"
            services = managed_services(
                managed=ManagedOryConfig(
                    kratos_admin_url=unused, kratos_public_url=unused, keto_read_url=unused,
                    keto_write_url=unused, hydra_admin_url=admin),
                session=http, policy=load_policy(tmp_path / "policy.toml"), engine=engine,
                credentials={}, apps=("example-game", "example-wiki"))
            for person in ("carol", "dave", "erin"):
                await _register(services.bindings, person)
                for room in ROOMS if person == "erin" else ROOMS[:1]:
                    await services.bindings.set_membership(
                        person_id=person, scope=room, member=True, source="sync")
            hydra.approve("hers", "carol")
            await services.bindings.set_lifecycle(
                person_id="carol", lifecycle=PersonLifecycle.SUSPENDED)
            await services.bindings.drop_membership_support(
                person_id="dave", scope=ROOMS[0], source="sync")
            await services.bindings.set_membership(
                person_id="erin", scope=ROOMS[0], member=False, source="operator")
            # Erin is in another room still. What was ended is owed once more, later.
            assert len(await services.reconcile()) == 1
            assert len(await services.bindings.incomplete_operations()) == 2
    finally:
        await engine.dispose()
    assert hydra.consents == []
    assert [end for end in hydra.ends if "client" in end] == [
        {"subject": person, "client": app}
        for person in ("carol", "dave") for app in ("example-game", "example-wiki")]


async def test_what_apps_were_told_ends_at_once_and_again_when_no_earlier_yes_can_come_back(
    store: SqlBindingStore,
) -> None:
    issuer, later, outside = _Issuer(down=True), timedelta(), {"alice", "bob"}

    async def in_a_unit(person: str) -> bool:
        if person == "unread":
            raise RuntimeError("room discovery is incomplete")
        return person not in outside

    cleanup = ClientSignInCleanup(
        store, issuer, apps=("game",), in_a_unit=in_a_unit,  # type: ignore[arg-type]
        now=lambda: datetime.now(UTC) + later)
    await _register(store, "unread")
    room = Scope(ScopeKind.ROOM, "signal/room")
    for person in ("unread", "bob"):
        await store.set_membership(person_id=person, scope=room, member=True, source="sync")
        await store.set_membership(person_id=person, scope=room, member=False, source="sync")
    await store.revoke_binding(account=Identifier("signal", "uuid", "sig-alice"))

    assert await cleanup.reconcile() == () and issuer.apps_ended == []
    issuer.down = False
    for _ in range(3):  # once now, however often she looks, and one unread person stops nobody
        assert await cleanup.reconcile() == ()
    assert sorted(issuer.apps_ended) == [("alice", "game"), ("bob", "game")]

    outside.remove("bob")  # who is back in a unit by then stays in the app
    later = YES_HELD_BACK
    assert len(await cleanup.reconcile()) == 2
    assert sorted(issuer.apps_ended) == [("alice", "game"), ("alice", "game"), ("bob", "game")]
    [waiting] = await store.incomplete_operations()
    assert waiting.snapshot["person"] == "unread"


async def test_an_unreadable_list_keeps_nobody_in_an_app_and_puts_nobody_out_twice(
    store: SqlBindingStore,
) -> None:
    issuer = _Issuer(unreadable="alice")
    for person in ("alice", "bob"):
        issuer.approve(person, f"{person}s", 0)
        await store.end_client_sign_ins(person)

    async def in_a_unit(_person: str) -> bool:
        return True

    cleanup = ClientSignInCleanup(
        store, issuer, apps=("game",), in_a_unit=in_a_unit)  # type: ignore[arg-type]
    await cleanup.reconcile()
    # Alice's list comes first and stops the rest of the lists, but nobody's apps.
    assert sorted(issuer.apps_ended) == [("alice", "game"), ("bob", "game")]
    await cleanup.reconcile()
    assert issuer.names("bob") == [] and issuer.names("alice") == ["alices"]
    assert len(issuer.apps_ended) == 2  # whoever signed in again meanwhile is left in


async def test_without_apps_the_end_of_a_membership_waits_for_no_room(
    store: SqlBindingStore,
) -> None:
    async def unread(_person: str) -> bool:
        raise RuntimeError("room discovery is incomplete")

    room = Scope(ScopeKind.ROOM, "signal/room")
    await store.set_membership(person_id="alice", scope=room, member=True, source="sync")
    await store.set_membership(person_id="alice", scope=room, member=False, source="sync")
    issuer = _Issuer(down=True)  # nor for the issuer
    cleanup = ClientSignInCleanup(store, issuer, in_a_unit=unread)  # type: ignore[arg-type]
    assert len(await cleanup.reconcile()) == 1 and issuer.asked == []
    assert await store.incomplete_operations() == ()


async def test_a_merged_identitys_client_sign_ins_are_all_cleared(store: SqlBindingStore) -> None:
    issuer = _Issuer()
    issuer.approve("bob", "bobs", 0)
    issuer.approve("alice", "hers", 0)
    await store.consolidate(survivor="alice", former="bob")
    await ClientSignInCleanup(store, issuer).reconcile()  # type: ignore[arg-type]
    assert issuer.names("bob") == [] and issuer.names("alice") == ["hers"]


async def test_the_person_is_told_when_an_ending_commits(
    store: SqlBindingStore, clean_pg_url: str,
) -> None:
    heard: asyncio.Queue[str] = asyncio.Queue()
    connection = await connect_listener(listen_dsn(clean_pg_url), "ending-test")
    try:
        await connection.add_listener(
            CHANGES_CHANNEL, lambda *args: heard.put_nowait(args[-1]))
        await store.revoke_binding(account=Identifier("signal", "uuid", "sig-alice"))
        await store.announce_client_sign_ins("bob")
        told = [decode_change(await asyncio.wait_for(heard.get(), 15)) for _ in range(3)]
    finally:
        await connection.close()
    assert told == [
        management_notice("accounts", "links", person="alice"),
        *(management_notice("client-sign-ins", person=person) for person in ("alice", "bob"))]

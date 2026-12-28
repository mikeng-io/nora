"""Connections given, tried, used, paused and ended over the real public door and the main
process's loop, each with a database login of its own, against stand-ins for the services."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from nora.app.api import build_public_door
from nora.app.connecting import Connecting, SetAside
from nora.app.connection_operations import connection_operations_route
from nora.app.connection_trials import Tried
from nora.app.connections_api import Connections, connections_route
from nora.app.given_keys import GivenKeyring
from nora.app.known_services import known_services
from nora.app.management_routes import who_connects
from nora.app.prices_api import DoorPrices, price_operations_route, prices_route
from nora.app.settings_api import (
    DoorSettings,
    manages_settings,
    settings_routes,
    told_changes,
)
from nora.app.status_api import RecordedHealth
from nora.app.usage_api import UsageReads, usage_routes
from nora.domain.access_contract import Action
from nora.domain.api import FreshProofStep, MissingProof, ProofWay
from nora.domain.connections import NoOutsideKeyError, OutsideAccount, key_now
from nora.domain.credentials import SecretValue
from nora.domain.resource_registry import INSTANCE
from nora.domain.usage import measured
from nora.infra.credentials import FileMasterKey, make_master_key
from nora.infra.sql.connections import ConnectionDesk, SqlConnections
from nora.infra.sql.credentials import CredentialCustody, CredentialDoor
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.infra.sql.usage import SqlUsage
from nora.music.wire import person_names
from nora.obs.tracing import root_span
from nora.people import read_by_management
from tests.infra.test_usage_record import Kept
from tests.process_logins import own_logins
from tests.web.test_management_reach_api import World, _allow, _h, _seeded

CONNECTIONS, OPERATIONS = "/v1/management/connections", "/v1/management/operations"
VALUE, OTHER = "planted-credential-5b1e77", "planted-credential-9c40d2"
HERS, ANOTHER = OutsideAccount("7001", "@her_bot"), OutsideAccount("7002", "@other_bot")
#: Who may only manage credentials, who holds every action, and who manages settings but no
#: credentials.
MANAGER, EVERYTHING, SETTER = "members", "wsadmin", "unitadmin"


@dataclass
class Nora:
    """The door and the main process over one database."""

    client: Any
    owner: Any
    main: Connecting
    keyring: GivenKeyring
    connections: Connections
    #: What each service answers to a value; one that is not here is turned away.
    answers: dict[str, Tried] = field(default_factory=dict)
    tried: list[str] = field(default_factory=list)
    fresh: dict[str, bool] = field(default_factory=lambda: {"is": True})
    world: Any = None
    #: What happens between a read of the changes, connections or an attempt and its release.
    meanwhile: Callable[[], Awaitable[Any]] = lambda: asyncio.sleep(0)

    async def sql(self, statement: str, **values: Any) -> list[Any]:
        async with self.owner.begin() as conn:
            result = await conn.execute(sa.text(statement), values)
            return list(result.all()) if result.returns_rows else []

    async def post(
        self, kind: str, subject: str, *, person: str = EVERYTHING, id_: str = "", **more: Any,
    ) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, headers=_h(person), json={
            "id": id_ or str(uuid4()), "kind": kind, "subject": subject, **more})
        return response.status, await response.json()

    async def shown(self, service: str, person: str = EVERYTHING) -> dict[str, Any]:
        body = await (await self.client.get(CONNECTIONS, headers=_h(person))).json()
        [item] = [i for i in body["payload"]["items"] if i["id"] == service]
        return dict(item)

    async def ask(self, kind: str, service: str, *, person: str = EVERYTHING, **more: Any) -> Any:
        """Ask for a change of what is shown now, and what is said of it at once."""
        if "revision" not in more and "trying" not in more:
            more["revision"] = (await self.shown(service))["revision"]
        status, body = await self.post(kind, service, person=person, **more)
        assert status in (200, 202), body
        return body["payload"]

    async def give(self, service: str, value: str, **more: Any) -> Any:
        name = "token" if service == "telegram" else "key"
        return await self.ask("give_credential", service, values={name: value}, **more)

    async def read(self, path: str, person: str = EVERYTHING) -> dict[str, Any]:
        return dict(await (await self.client.get(
            f"/v1/management/{path}", headers=_h(person))).json())

    async def items(self, collection: str, person: str = EVERYTHING) -> list[dict[str, Any]]:
        body = await self.read(collection, person)
        assert body["outcome"] == "ok", body
        return list(body["payload"]["items"])

    async def told(self, id_: str, person: str = EVERYTHING) -> dict[str, Any]:
        body = await (await self.client.get(f"{OPERATIONS}/{id_}", headers=_h(person))).json()
        return dict(body["payload"])

    async def done(
        self, asked: dict[str, Any], person: str = EVERYTHING,
    ) -> tuple[str, str | None]:
        """What became of it once the main process has had its turn."""
        assert asked["outcome"] == "pending", asked
        await self.main.once()
        told = await self.told(asked["id"], person)
        return told["outcome"], told["reason"]

    async def connect_telegram(self) -> None:
        self.answers[VALUE] = Tried("works", HERS)
        given = await self.give("telegram", VALUE)
        await self.main.once()
        accepted = await self.ask("accept_account", "telegram", trying=given["id"],
                                  account="@her_bot")
        assert await self.done(accepted) == ("complete", None)

    async def key(self, service: str = "tavily") -> str | None:
        """The key a call of `service` would be made with now."""
        asker = self.keyring.given(service)
        assert asker is not None
        try:
            return await key_now(asker)
        except NoOutsideKeyError:
            return None


@pytest.fixture
def logins(clean_pg_url: str) -> Iterator[dict[str, str]]:
    with own_logins(clean_pg_url) as made:
        yield made


@pytest.fixture
async def nora(
    clean_pg_url: str, logins: dict[str, str], aiohttp_client: Any, tmp_path: Path,
    example_config: Any,
) -> AsyncIterator[Nora]:
    world: World = await _seeded(tmp_path)
    owner = create_sql_engine(clean_pg_url)
    engines = {part: create_sql_engine(logins[part]) for part in ("door", "main")}
    public = make_master_key(tmp_path / "master")
    services = tuple(
        replace(service, connects=service.id in ("telegram", "tavily"), part=None)
        for service in known_services(example_config))
    custody = CredentialCustody(
        engines["main"], instance="nora", keys=[FileMasterKey.read(tmp_path / "master")])
    desk = ConnectionDesk(engines["main"], custody)
    keyring = GivenKeyring(custody, desk, [s for s in services if s.id == "tavily"])
    connections = Connections(
        lambda _: services, world.policy, RecordedHealth((), SqlHealthHistory(owner)),
        SqlSetupReads(engines["door"]),
        SqlConnections(engines["door"], sealing=CredentialDoor(
            engines["door"], instance="nora", key=public)),
        person_names(world.bindings.person))
    made = Nora(None, owner, None, keyring, connections)  # type: ignore[arg-type]
    made.world = world

    async def _trial(value: SecretValue) -> Tried:
        made.tried.append(value.reveal())
        return made.answers.get(value.reveal(), Tried("turned_away"))

    made.main = Connecting(desk, services, lambda _used: {}, custody=custody,
                           trials={"telegram": _trial, "tavily": _trial}, changed=keyring.refresh)

    async def _missing(_caller: Any) -> MissingProof | None:
        return None if made.fresh["is"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    await world.add(*(_allow(person, action, INSTANCE) for person, action in (
        (MANAGER, Action.MANAGE_CREDENTIALS), (EVERYTHING, Action.MANAGE_CREDENTIALS),
        (EVERYTHING, Action.MANAGE_SETTINGS), (SETTER, Action.MANAGE_SETTINGS))))
    of_connections = who_connects(world.topology, world.authority)

    async def who(caller: Any, read: Callable[[Any], Awaitable[Any]]) -> Any:
        async def _then(held: Any) -> Any:
            found = await read(held)
            await made.meanwhile()
            return found
        return await of_connections(caller, _then)

    of_settings = functools.partial(read_by_management, topology=world.topology,
                                    authority=world.authority, manages=manages_settings)
    of_changes = functools.partial(read_by_management, topology=world.topology,
                                   authority=world.authority, manages=told_changes)

    async def _changes(caller: Any, read: Callable[[Any], Awaitable[Any]]) -> Any:
        async def _then(kinds: Any) -> Any:
            found = await read(kinds)
            await made.meanwhile()
            return found
        return await of_changes(caller, _then)

    names, unused = person_names(world.bindings.person), cast("Any", None)
    prices = DoorPrices(SqlPrices(engines["door"]), names)
    # Two months on, when the sum of what belongs to no unit is told.
    usage = UsageReads(SqlUsage(engines["door"]), "UTC", str,
                       clock=lambda: datetime.now(UTC) + timedelta(days=62))
    made.client = await aiohttp_client(build_public_door(
        routes=(
            connections_route(connections, who=who),
            prices_route(prices, by_management=of_settings),
            *usage_routes(usage, by_management=of_settings),
            *settings_routes(
                DoorSettings(example_config, SqlSettingReads(engines["door"]), unused, names),
                by_management=of_settings, by_changes=_changes)),
        operations=(
            connection_operations_route(connections, who=who, fresh_proof=_missing),
            price_operations_route(prices, by_management=of_settings, fresh_proof=_missing)),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    try:
        yield made
    finally:
        for engine in engines.values():
            await engine.dispose()
        await owner.dispose()


async def test_a_key_is_given_tried_put_in_use_and_used(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works")
    before = await nora.shown("tavily")
    assert (before["state"], before["offers"], await nora.key()) == (
        "not_set_up", ["connect"], None)

    given = await nora.give("tavily", VALUE)
    assert (given["outcome"], given["state"]) == ("pending", "asked")
    meanwhile = await nora.shown("tavily")
    assert (meanwhile["state"], meanwhile["trying"], meanwhile["offers"]) == (
        "connecting", given["id"], [])
    assert await nora.key() is None  # it does not count before it was tried

    assert await nora.done(given) == ("complete", None)
    assert (nora.tried, await nora.key()) == ([VALUE], VALUE)
    after = await nora.shown("tavily")
    assert (after["state"], after["offers"], after["account"]) == (
        "connected", ["replace", "pause", "disconnect"], None)
    assert after["credential"]["by"] == {"id": EVERYTHING, "name": "Wsadmin"}
    assert after["credential"]["since"]
    assert after["revision"] not in (before["revision"], given["id"])


async def test_which_key_she_has_is_named_anew_only_with_another_one(nora: Nora) -> None:
    """So `ModelAnswers` knows whether what a provider said is still of the key she has."""
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("works")})
    seen = [nora.keyring.version("tavily")]

    async def then(asked: Any) -> None:
        assert await nora.done(asked) == ("complete", None)
        seen.append(nora.keyring.version("tavily"))

    await then(await nora.give("tavily", VALUE))
    await then(await nora.ask("pause_connection", "tavily"))
    await then(await nora.ask("resume_connection", "tavily"))
    await then(await nora.give("tavily", OTHER))
    none, first, paused, again, second = seen
    assert (none, paused) == (None, None)
    assert first and second and first == again != second
    assert not {VALUE, OTHER} & {first, second}, "its name, and never the key"


@pytest.mark.parametrize(("answer", "reason"), [
    ("turned_away", "turned_away"), ("no_answer", "no_answer"), ("failed", "failed")])
async def test_a_wrong_one_goes_and_the_one_in_use_was_never_interrupted(
    nora: Nora, answer: Any, reason: str,
) -> None:
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried(answer)})
    await nora.done(await nora.give("tavily", VALUE))
    used = await nora.shown("tavily")

    wrong = await nora.give("tavily", OTHER)
    assert (await nora.shown("tavily"))["state"] == "connected"
    assert await nora.done(wrong) == ("rejected", reason)

    assert (await nora.key(), await nora.shown("tavily")) == (VALUE, used)
    assert [tuple(row) for row in await nora.sql("SELECT state FROM credential")] == [("active",)]


async def test_a_first_account_counts_once_somebody_with_every_right_says_it_is_meant(
    nora: Nora,
) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    assert (await nora.shown("telegram", MANAGER))["offers"] == []
    refused = await nora.give("telegram", VALUE, person=MANAGER)
    assert (refused["outcome"], refused["reason"]) == ("rejected", "not_allowed")

    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    told = await nora.told(given["id"])
    assert (told["outcome"], told["state"], told["account"]) == ("pending", "answered", "@her_bot")
    waits = await nora.shown("telegram")
    assert (waits["state"], waits["bound"], waits["credential"]) == ("waiting", False, None)

    for person, account, reason in (
            (MANAGER, "@her_bot", "not_allowed"), (EVERYTHING, "@other_bot", "no_such_attempt")):
        accepted = await nora.ask("accept_account", "telegram", person=person,
                                  trying=given["id"], account=account)
        if accepted["outcome"] == "pending":
            await nora.main.once()
            accepted = await nora.told(accepted["id"])
        assert (accepted["outcome"], accepted["reason"]) == ("rejected", reason), person
    assert (await nora.shown("telegram"))["state"] == "waiting"

    accepted = await nora.ask("accept_account", "telegram", trying=given["id"],
                              account="@her_bot")
    assert await nora.done(accepted) == ("complete", None)
    assert (await nora.told(given["id"]))["outcome"] == "complete"
    used = await nora.shown("telegram")
    assert (used["state"], used["account"], used["bound"]) == ("connected", "@her_bot", True)


async def test_a_door_that_lies_about_the_right_still_connects_no_first_account(
    nora: Nora,
) -> None:
    """The main process goes by what is recorded, and by nothing the door left out."""
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    forged = str(uuid4())
    async with nora.connections.reads._engine.begin() as door:
        await door.execute(sa.text(
            "SELECT nora_ask_connection(:forged, 'accept_account', 'alice', "
            "jsonb_build_object('subject', 'telegram', 'trying', cast(:id AS text), "
            "'account', '@her_bot'))"), {"id": given["id"], "forged": forged})
    await nora.main.once()
    assert [row[0] for row in await nora.sql(
        "SELECT detail FROM managed_operation WHERE operation_id = :id", id=forged)] == [
            "not_allowed"]
    assert (await nora.shown("telegram"))["state"] == "waiting"


async def test_a_door_that_forges_whose_account_it_is_changes_nothing(nora: Nora) -> None:
    """As it can where it still has the login of the tables' owner."""
    await nora.connect_telegram()
    nora.answers[OTHER] = Tried("no_answer")
    seen = (await nora.shown("telegram"))["revision"]
    given = await nora.give("telegram", OTHER)
    accepted, forged = str(uuid4()), {"now": "answered", "account": {
        "key": HERS.key, "name": HERS.name}}
    await nora.sql("UPDATE managed_operation SET steps = cast(:steps AS jsonb) "
                   "WHERE operation_id = :id", steps=json.dumps(forged), id=given["id"])
    await nora.sql("INSERT INTO managed_operation (operation_id, kind, state, snapshot) VALUES "
                   "(:id, 'accept_account', 'pending', cast(:asked AS jsonb))", id=accepted,
                   asked=json.dumps({"subject": "telegram", "trying": given["id"],
                                     "account": HERS.name, "everything": True}))
    nora.answers[OTHER] = Tried("works", ANOTHER)
    await nora.main.once()
    assert (await nora.shown("telegram"))["revision"] == seen
    [used] = await nora.sql("SELECT operation_id FROM credential WHERE state = 'active'")
    assert used[0] != given["id"]


async def test_another_account_is_refused_also_after_a_disconnect(nora: Nora) -> None:
    await nora.connect_telegram()
    nora.answers[OTHER] = Tried("works", ANOTHER)
    assert await nora.done(await nora.give("telegram", OTHER)) == ("rejected", "other_account")
    assert (await nora.shown("telegram"))["state"] == "connected"

    assert await nora.done(await nora.ask("disconnect", "telegram")) == ("complete", None)
    gone = await nora.shown("telegram")
    assert (gone["state"], gone["credential"], gone["bound"], gone["account"]) == (
        "not_set_up", None, True, "@her_bot")
    assert not await nora.sql("SELECT 1 FROM credential")

    assert await nora.done(await nora.give("telegram", OTHER)) == ("rejected", "other_account")
    # The same one comes back by whoever may manage credentials, and nothing is asked again.
    assert (await nora.shown("telegram", MANAGER))["offers"] == ["connect"]
    back = await nora.give("telegram", VALUE, person=MANAGER)
    assert await nora.done(back, MANAGER) == ("complete", None)


async def test_a_paused_one_is_handed_to_nobody_and_keeps_what_it_has(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works")
    await nora.done(await nora.give("tavily", VALUE))
    assert await nora.done(await nora.ask("pause_connection", "tavily")) == ("complete", None)
    paused = await nora.shown("tavily")
    assert (paused["state"], paused["offers"], await nora.key()) == (
        "paused", ["replace", "resume", "disconnect"], None)
    assert paused["credential"] is not None

    # A new key for a paused one is tried and kept, and does not wake it.
    nora.answers[OTHER] = Tried("works")
    assert await nora.done(await nora.give("tavily", OTHER)) == ("complete", None)
    assert ((await nora.shown("tavily"))["state"], await nora.key()) == ("paused", None)
    assert await nora.done(await nora.ask("resume_connection", "tavily")) == ("complete", None)
    assert await nora.key() == OTHER

    assert await nora.done(await nora.ask("disconnect", "tavily")) == ("complete", None)
    assert (await nora.key(), (await nora.shown("tavily"))["credential"]) == (None, None)


class Platforms:
    """The registry as `SetAside` uses it: one live platform, opened when its bridge answers."""

    def __init__(self) -> None:
        self.adapters, self.live = {"telegram": object()}, True
        self.identities: dict[str, Any] = {}
        self.answers = asyncio.Event()

    @property
    def states(self) -> dict[str, str]:
        return {"telegram": "live" if self.live else "not_set_up"}

    def is_live(self, _platform: str) -> bool:
        return self.live

    def set_aside(self, _platform: str) -> None:
        self.live = False

    async def recover(self, _platform: str) -> None:
        await self.answers.wait()
        self.live = True


async def test_one_that_is_gone_on_with_before_its_bridge_asked_is_open_again(nora: Nora) -> None:
    await nora.connect_telegram()
    platforms = Platforms()
    nora.main._platforms = SetAside(platforms)

    async def settled(kind: str) -> bool:
        assert await nora.done(await nora.ask(kind, "telegram")) == ("complete", None)
        for _ in range(3):
            await asyncio.sleep(0)
        return platforms.live

    platforms.answers.set()  # its bridge runs on: it never heard of the pause
    assert [await settled("pause_connection"), await settled("resume_connection")] == [False, True]

    # Paused again before it was open, it stays closed when the bridge answers after all.
    platforms.answers.clear()
    for kind in ("pause_connection", "resume_connection", "pause_connection"):
        assert await settled(kind) is False
    platforms.answers.set()
    await asyncio.sleep(0.01)
    assert platforms.live is False


async def test_what_was_given_for_a_service_she_does_not_know_blocks_no_later_one(
    nora: Nora,
) -> None:
    known = nora.main._services.pop("tavily")
    assert await nora.done(await nora.give("tavily", VALUE)) == ("rejected", "not_offered")
    assert not await nora.sql("SELECT 1 FROM credential")
    nora.main._services["tavily"] = known
    nora.answers[OTHER] = Tried("works")
    assert await nora.done(await nora.give("tavily", OTHER)) == ("complete", None)


async def test_a_key_that_does_not_open_is_tried_once_until_another_takes_its_place(
    nora: Nora, caplog: pytest.LogCaptureFixture,
) -> None:
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("works")})
    assert await nora.done(await nora.give("tavily", VALUE)) == ("complete", None)
    nora.keyring._held.clear()  # as after a start
    await nora.sql("UPDATE credential SET sealed_data_key = sealed_data_key || '\\x00'::bytea")
    for _ in range(3):
        await nora.main.once()
    assert await nora.key() is None
    failed = "SELECT 1 FROM credential_event WHERE act = 'open' AND failure IS NOT NULL"
    assert len(await nora.sql(failed)) == 1
    assert caplog.text.count("does not open") == 1
    assert await nora.done(await nora.give("tavily", OTHER)) == ("complete", None)
    assert await nora.key() == OTHER


async def test_a_change_of_what_somebody_no_longer_sees_is_refused(nora: Nora) -> None:
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("works")})
    await nora.done(await nora.give("tavily", VALUE))
    seen = (await nora.shown("tavily"))["revision"]
    late = await nora.give("tavily", OTHER)
    # Both were asked of the same sight, and the first one to be carried out changed it.
    pause = await nora.ask("pause_connection", "tavily", revision=seen)
    assert await nora.done(late) == ("complete", None)
    assert (await nora.told(pause["id"]))["reason"] == "stale_revision"
    again = await nora.ask("disconnect", "tavily", revision=seen)
    assert (again["outcome"], again["reason"]) == ("rejected", "stale_revision")
    assert await nora.key() == OTHER


async def test_one_is_tried_at_a_time_and_a_stuck_one_is_cleared(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    first = await nora.give("telegram", VALUE)
    second = await nora.give("telegram", OTHER)
    assert (second["outcome"], second["reason"]) == ("rejected", "waiting")
    await nora.main.once()

    await nora.sql("UPDATE managed_operation SET created_at = now() - interval '11 minutes'")
    await nora.main.once()
    assert (await nora.told(first["id"]))["reason"] == "lapsed"
    assert not await nora.sql("SELECT 1 FROM credential")
    assert (await nora.shown("telegram"))["offers"] == ["connect"]

    third = await nora.give("telegram", VALUE)
    await nora.main.once()
    left = await nora.ask("leave_connecting", "telegram", trying=third["id"])
    assert await nora.done(left) == ("complete", None)
    assert (await nora.told(third["id"]))["reason"] == "left"
    assert not await nora.sql("SELECT 1 FROM credential")


async def test_two_given_at_the_same_moment_leave_the_first_to_be_tried(nora: Nora) -> None:
    nora.answers.update({VALUE: Tried("works", HERS), OTHER: Tried("works", ANOTHER)})
    first = await nora.give("telegram", VALUE)
    # Asked by a door that saw nothing under way.
    second = await nora.connections.reads.ask_connection(
        str(uuid4()), "give_credential", "telegram", person_id=EVERYTHING,
        asked={"revision": "none"}, value=("token", SecretValue(OTHER)))
    assert second is not None
    await nora.main.once()
    assert (await nora.told(second.id))["reason"] == "waiting"
    assert ((await nora.told(first["id"]))["account"], nora.tried) == ("@her_bot", [VALUE])


async def test_a_disconnect_takes_what_is_being_tried_with_it(nora: Nora) -> None:
    await nora.connect_telegram()
    seen = (await nora.shown("telegram"))["revision"]
    ending = await nora.ask("disconnect", "telegram", revision=seen)
    # It comes to its turn after the end that was asked first.
    late = await nora.give("telegram", OTHER)
    assert await nora.done(ending) == ("complete", None)
    assert (await nora.told(late["id"]))["reason"] == "left"
    assert not await nora.sql("SELECT 1 FROM credential")


async def test_the_door_can_ask_and_can_neither_settle_nor_ask_anything_else(nora: Nora) -> None:
    asked = await nora.give("tavily", VALUE)
    door = nora.connections.reads._engine
    async with door.begin() as conn:  # what it carries out itself today
        await conn.execute(sa.text("INSERT INTO managed_operation (operation_id, kind, state) "
                                   "VALUES ('of-people', 'update_profile', 'pending')"))
    for statement in (
        "INSERT INTO managed_operation (operation_id, kind, state) VALUES ('x', 'disconnect', "
        "'complete')",
        "UPDATE managed_operation SET state = 'complete' WHERE kind = 'give_credential'",
        "UPDATE managed_operation SET kind = 'update_profile' WHERE kind = 'give_credential'",
        "UPDATE managed_operation SET kind = 'disconnect' WHERE operation_id = 'of-people'",
        "DELETE FROM managed_operation WHERE kind = 'give_credential'",
        "DELETE FROM row_history",
        "SELECT 1 FROM credential",
        "UPDATE connection SET account_key = '7002'",
        "INSERT INTO host_connection (service) VALUES ('telegram')",
        "SELECT nora_ask_connection('x', 'grant_admin', 'alice', '{}')",
    ):
        with pytest.raises(DBAPIError) as refused:
            async with door.begin() as conn:
                await conn.execute(sa.text(statement))
        assert getattr(refused.value.orig, "sqlstate", None) == "42501", statement
    assert (await nora.told(asked["id"]))["outcome"] == "pending"


@pytest.mark.parametrize("process", ["door", "analytics"])
async def test_a_login_that_puts_itself_in_the_catalog_settles_no_connection(
    nora: Nora, logins: dict[str, str], process: str,
) -> None:
    """A temporary table comes before the server's own of that name where a search does not say."""
    asked = await nora.give("tavily", VALUE)
    # So that the rule alone holds it, and not that its login lacks the right.
    login = make_url(logins[process]).username
    await nora.sql(f"GRANT INSERT, UPDATE, DELETE ON managed_operation TO {login}")
    engine = create_sql_engine(logins[process])
    try:
        for statement in (
            "INSERT INTO managed_operation (operation_id, kind, state) VALUES "
            "('forged', 'pause_connection', 'pending')",
            "UPDATE managed_operation SET state = 'complete' WHERE kind = 'give_credential'",
            "DELETE FROM managed_operation WHERE kind = 'give_credential'",
        ):
            with pytest.raises(DBAPIError) as refused:
                async with engine.begin() as conn:
                    await conn.execute(sa.text(
                        "SET LOCAL search_path = pg_temp, pg_catalog, public"))
                    await conn.execute(sa.text(
                        "CREATE TEMP TABLE pg_class (oid oid, relowner oid) ON COMMIT DROP"))
                    await conn.execute(sa.text(
                        "INSERT INTO pg_temp.pg_class SELECT 'public.managed_operation'::regclass, "
                        "oid FROM pg_catalog.pg_roles WHERE rolname = current_user"))
                    await conn.execute(sa.text(statement))
            assert "the main process alone" in str(refused.value.orig), statement
    finally:
        await engine.dispose()
    assert (await nora.told(asked["id"]))["outcome"] == "pending"


@pytest.mark.parametrize("process", ["door", "main", "presence"])
async def test_a_login_writes_no_history_through_a_table_of_its_own(
    nora: Nora, logins: dict[str, str], process: str,
) -> None:
    engine = create_sql_engine(logins[process])
    try:
        with pytest.raises(DBAPIError) as refused:
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "CREATE TEMP TABLE managed_person (person_id text) ON COMMIT DROP"))
                await conn.execute(sa.text(
                    "CREATE TRIGGER forged AFTER INSERT ON pg_temp.managed_person FOR EACH ROW "
                    "EXECUTE FUNCTION public.nora_row_history('person_id')"))
                await conn.execute(sa.text(
                    "INSERT INTO pg_temp.managed_person VALUES ('nobody-real')"))
        assert "permission denied for function" in str(refused.value.orig)
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO managed_person (person_id) VALUES ('somebody')"))
    finally:
        await engine.dispose()
    # A real table keeps its history whoever writes there, and the forged one left none.
    kept = await nora.sql("SELECT row_key ->> 'person_id' FROM row_history "
                          "WHERE table_name = 'managed_person'")
    assert [row[0] for row in kept] == ["somebody"]


async def test_asked_again_after_a_lost_reply_it_is_told_and_nothing_is_given_twice(
    nora: Nora,
) -> None:
    id_ = str(uuid4())
    given = await nora.give("tavily", OTHER, id_=id_)
    assert await nora.done(given) == ("rejected", "turned_away")
    again = await nora.give("tavily", VALUE, id_=id_)
    assert (again["outcome"], again["reason"]) == ("rejected", "turned_away")
    await nora.main.once()
    assert nora.tried == [OTHER]
    # Somebody else's id says nothing.
    status, body = await nora.post("give_credential", "tavily", id_=id_, person=MANAGER,
                                   values={"key": VALUE}, revision="none")
    assert (status, body["outcome"], body["payload"]) == (200, "rejected", None)


async def test_only_whoever_may_with_fresh_proof_and_a_value_that_can_be_one(nora: Nora) -> None:
    fits = {"values": {"key": VALUE}, "revision": "none"}
    for person in ("viewer", "spaceadmin"):
        _, body = await nora.post("give_credential", "tavily", person=person, **fits)
        assert body["outcome"] == "denied", person
    nora.fresh["is"] = False
    status, body = await nora.post("give_credential", "tavily", **fits)
    assert (status, body["error"]) == (403, "fresh_proof_required")
    nora.fresh["is"] = True
    for value in ("", "seven-c", "two words", "a\r\nX-Evil: 1", "x" * 3001, "pass wörd"):
        status, body = await nora.post("give_credential", "tavily",
                                       values={"key": value}, revision="none")
        assert (status, body) == (400, {"error": "bad_request"}), len(value)
    for service, values in (("exa", {"key": VALUE}), ("nothing", {"key": VALUE}),
                            ("tavily", {"token": VALUE})):
        _, body = await nora.post("give_credential", service, values=values, revision="none")
        assert body["payload"]["reason"] == "not_offered", service
    assert not await nora.sql("SELECT 1 FROM managed_operation")


async def test_what_the_host_holds_is_not_changed_here_whatever_the_door_says(
    nora: Nora,
) -> None:
    nora.answers[VALUE] = Tried("works")
    given = await nora.give("tavily", VALUE)
    nora.main._at_host = lambda _used: {"tavily": None}
    assert await nora.done(given) == ("rejected", "at_host")
    assert (nora.tried, await nora.key()) == ([], None)
    told = await nora.shown("tavily")
    assert (told["at_host"], told["offers"]) == (True, [])
    refused = await nora.ask("give_credential", "tavily", values={"key": VALUE})
    assert refused["reason"] == "at_host"


async def test_a_value_is_in_no_answer_log_span_error_or_row(
    nora: Nora, caplog: pytest.LogCaptureFixture, exported_spans: Any,
) -> None:
    answers: list[str] = []
    marker = "log-marker-73be"
    caplog.set_level(logging.DEBUG, logger="sqlalchemy")
    nora.answers[VALUE] = Tried("works")

    async def keep(answer: Any) -> Any:
        answers.append(repr(answer))
        return answer

    with caplog.at_level(logging.DEBUG), root_span("connections.test", marker=marker):
        logging.getLogger("nora.test").info(marker)
        used = await keep(await nora.give("tavily", VALUE))
        await keep(await nora.done(used))
        assert await nora.key() == VALUE
        await keep(await nora.shown("tavily"))
        await keep(await nora.done(await nora.give("tavily", OTHER)))
        await keep(await nora.post("give_credential", "tavily", values={"key": f"{VALUE} x"},
                                   revision="none"))
        nora.answers.clear()

        async def broken(_value: SecretValue) -> Tried:
            raise RuntimeError(f"the service said: {VALUE} is wrong")

        nora.main._trials = {"tavily": broken}
        await keep(await nora.give("tavily", VALUE))
        await nora.main.once()
        await nora.sql("UPDATE managed_operation SET created_at = now() - interval '11 minutes'")
        await nora.main.once()
        await keep(await nora.done(await nora.ask("disconnect", "tavily")))

    tables = [row[0] for row in await nora.sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    rows = "\n".join([str(row[0]) for table in tables
                      for row in await nora.sql(f'SELECT t::text FROM "{table}" t')])  # noqa: S608
    spans = "\n".join(f"{span.name} {dict(span.attributes)} {span.status.description} "
                      f"{[(event.name, dict(event.attributes)) for event in span.events]}"
                      for span in exported_spans.get_finished_spans())
    logs = "\n".join([caplog.text, *(repr(vars(record)) for record in caplog.records)])
    # Each place holds something of what went on, so an empty one hides nothing.
    for name, place, sign in (("answers", "\n".join(answers), "tavily"),
                              ("rows", rows, "give_credential"), ("spans", spans, marker),
                              ("logs", logs, marker)):
        assert sign in place, name
        for value in (VALUE, OTHER, VALUE.encode().hex()):
            assert value not in place, name


RATES = {"currency": "USD", "input": "1", "cached": "1", "output": "1"}


async def test_connections_and_prices_share_the_journal_and_an_id_of_one_is_not_the_others(
    nora: Nora,
) -> None:
    nora.answers[VALUE] = Tried("works")
    given = await nora.give("tavily", VALUE)
    assert await nora.done(given) == ("complete", None)
    of_a_price: dict[str, Any] = {"price": RATES, "applies": "every_call", "revision": "0" * 32}
    # The id of the one is refused for the other, whichever was first.
    _, taken = await nora.post("set_price", "m", id_=given["id"], **of_a_price)
    assert (taken["outcome"], taken["payload"]) == ("rejected", None)
    assert await nora.items("prices") == []

    _, stale = await nora.post("set_price", "m", **of_a_price)
    assert stale["payload"]["reason"] == "stale_revision"
    status, priced = await nora.post(
        "set_price", "m", **{**of_a_price, "revision": stale["payload"]["revision"]})
    assert (status, priced["outcome"]) == (200, "complete")
    id_ = priced["payload"]["id"]
    _, taken = await nora.post("pause_connection", "tavily", id_=id_, revision=given["id"])
    assert (taken["outcome"], taken["payload"]) == ("rejected", None)
    assert (await nora.shown("tavily"))["state"] == "connected"

    assert [(await nora.told(one))["kind"] for one in (given["id"], id_)] == [
        "give_credential", "set_price"]
    assert [(one["change"], one["subject"]) for one in await nora.items(
        "configuration-changes")] == [("price", "m"), ("credential_given", "tavily")]


async def test_the_trial_of_a_models_key_is_in_no_units_usage_and_brings_no_price(
    nora: Nora, clean_pg_url: str,
) -> None:
    async def _asks_a_model(_value: SecretValue) -> Tried:
        with measured("other", "tried-model") as call:
            call.tell(input=9, output=2)
        return Tried("works")

    nora.main._trials = {"tavily": _asks_a_model}
    kept = Kept(nora.owner)
    assert await nora.done(await nora.give("tavily", VALUE)) == ("complete", None)
    [row] = await kept.rows()
    assert (row.job, row.model, row.unit_key, row.pass_id) == ("other", "tried-model", None, None)

    assert await nora.items("usage?days=14&grouping=model") == []
    [alone] = await nora.items(f"usage?month={row.at:%Y-%m}&grouping=model")
    assert (alone["value"], alone["calls"], alone["input_tokens"], alone["output_tokens"]) == (
        None, 1, 9, 2)
    assert await nora.items("prices") == []

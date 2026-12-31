"""The operator at the private door over PostgreSQL, served by the main process under its own
login, with its loops beside it and the public door over the same record: what they read and
change there, whom that is recorded for, and that the public door knows nothing of them."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
import tomlkit
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.trace import SpanKind

from nora.access import IdentityAccess
from nora.app.api import (
    build_private_door,
    build_public_door,
    private_operations,
    private_routes,
    public_operations,
    public_routes,
)
from nora.app.connecting import Connecting
from nora.app.connection_trials import Tried
from nora.app.connections_api import door_connections
from nora.app.live_settings import LiveSettings, SettingsLoop
from nora.app.operator_door import (
    OperatorParts,
    operator_operations,
    operator_parts,
    operator_routes,
)
from nora.app.settings import import_settings
from nora.config import load
from nora.domain.access_contract import Action
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.connections import OutsideAccount
from nora.domain.credentials import SecretValue
from nora.domain.managed import OPERATOR_ACTOR
from nora.domain.resource_registry import INSTANCE
from nora.infra.credentials import FileMasterKey, make_master_key
from nora.infra.sql.connections import ConnectionDesk
from nora.infra.sql.credentials import CredentialCustody
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.obs import tracing
from nora.obs.metrics import Metrics
from nora.obs.tracing import root_span
from nora.persons import Persons
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.web.v1.services import Services, issue_service_credential
from tests.infra.test_settings_store import GENERATED, _write
from tests.process_logins import own_logins
from tests.web.test_management_reach_api import World, _allow, _h, _seeded

TOKEN = "generated-operator-token"  # noqa: S105
OPERATOR = {"Authorization": f"Bearer {TOKEN}"}
OPERATIONS = "/v1/management/operations"
VALUE, OTHER = "planted-credential-5b1e77", "planted-credential-9c40d2"
HERS = OutsideAccount("7001700170", "@her_bot")
#: Every read of the operator's but the lessons, each with what it needs to be asked.
READS = (
    "/v1/management/settings", "/v1/management/doctrine-layers",
    "/v1/management/configuration-changes", "/v1/management/connections",
    "/v1/management/prices", "/v1/management/usage?days=14", "/v1/management/passes",
    "/v1/management/pass-counts", "/v1/system/setups")
RATES = {"currency": "USD", "input": "1", "cached": "1", "output": "2"}
#: One change of each kind of thing, as it is asked for first.
CHANGES: dict[str, dict[str, Any]] = {
    "set_setting": {"subject": "llm.model", "value": "new/model", "seen": "generated/model"},
    "set_price": {"subject": "a/model", "price": RATES, "applies": "every_call",
                  "revision": "unseen"},
    "turn_on_feature": {"subject": "gallery"},
    "give_credential": {"subject": "tavily", "values": {"key": VALUE}, "revision": "none"},
}


@dataclass
class Nora:
    private: Any
    public: Any
    owner: Any
    connecting: Connecting
    world: World
    answers: dict[str, Tried] = field(default_factory=dict)

    async def sql(self, statement: str, **values: Any) -> list[Any]:
        async with self.owner.begin() as conn:
            result = await conn.execute(sa.text(statement), values)
            return list(result.all()) if result.returns_rows else []

    async def read(self, path: str) -> dict[str, Any]:
        response = await self.private.get(path, headers=OPERATOR)
        body: dict[str, Any] = await response.json()
        assert (response.status, body["outcome"]) == (200, "ok"), (path, body)
        return body

    async def items(self, path: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = (await self.read(path))["payload"]["items"]
        return found

    async def one(self, path: str, id_: str) -> dict[str, Any]:
        return next(item for item in await self.items(path) if item["id"] == id_)

    async def ask(self, kind: str, *, id_: str = "", **of: Any) -> dict[str, Any]:
        response = await self.private.post(OPERATIONS, headers=OPERATOR, json={
            "id": id_ or str(uuid4()), "kind": kind, **of})
        body: dict[str, Any] = await response.json()
        assert response.status == 200, body
        return body

    async def give(self, service: str, name: str, value: str) -> dict[str, Any]:
        shown = await self.one(READS[3], service)
        asked: dict[str, Any] = (await self.ask(
            "give_credential", subject=service, values={name: value},
            revision=shown["revision"]))["payload"]
        return asked

    def signed_in(self, proved_at: datetime) -> None:
        """`wsadmin`, who proved strongly who they are at that time."""
        self.world.sessions.mint("token-wsadmin", PersonSession(
            session_id="sess-wsadmin", external_id="wsadmin", authenticated_at=proved_at,
            expires_at=datetime.now(UTC) + timedelta(days=1), methods=("webauthn",),
            proofs=(SessionProof(proved_at, second_factor=True),)))

    async def became(self, asked: dict[str, Any]) -> tuple[str, str | None]:
        """What became of it once the main process has had its turn."""
        assert asked["outcome"] == "pending", asked
        await self.connecting.once()
        told = (await self.read(f"{OPERATIONS}/{asked['id']}"))["payload"]
        return told["outcome"], told["reason"]


def _write_custody(path: Path, key_file: Path, public_key: str) -> None:
    data = tomlkit.parse(path.read_text("utf-8"))
    data["custody"] = {"instance": "generated", "public_key": public_key,
                       "master_key_file": str(key_file)}
    path.write_text(tomlkit.dumps(data), "utf-8")


@pytest.fixture
def server_spans(exported_spans: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """`exported_spans`, with those that the doors open for each request they serve."""
    provider = TracerProvider(sampler=tracing.build_sampler())
    provider.add_span_processor(SimpleSpanProcessor(exported_spans))
    monkeypatch.setattr(tracing.trace, "get_tracer_provider", lambda: provider)
    return exported_spans


@pytest.fixture
async def nora(
    server_spans: Any, clean_pg_url: str, aiohttp_client: Any, tmp_path: Path,
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Nora]:
    monkeypatch.setenv("GENERATED_KEY", "generated")
    path, key_file = example_config_path, tmp_path / "master"
    owner = create_sql_engine(clean_pg_url)
    _write(path, GENERATED)
    await import_settings(owner, path, operation_id="generated-import", actor=None)
    _write(path, dict.fromkeys(GENERATED), source="database")
    _write_custody(path, key_file, make_master_key(key_file).text)
    cfg = await asyncio.to_thread(load, path, require_secrets=False)
    world: World = await _seeded(tmp_path)
    await world.add(*(_allow("wsadmin", action, INSTANCE)
                      for action in (Action.MANAGE_SETTINGS, Action.MANAGE_CREDENTIALS)))
    with own_logins(clean_pg_url) as logins:
        main, door = (create_sql_engine(logins[name]) for name in ("main", "door"))
        parts: Any = operator_parts(
            cfg, main, policy=world.policy, access=IdentityAccess.for_files(
                Persons({}, {}), world.policy))
        known = tuple(replace(one, connects=one.id in ("telegram", "tavily"), part=None)
                      for one in parts.connections.services(None))
        parts = replace(parts, connections=replace(
            parts.connections, services=lambda _started: known))
        custody = CredentialCustody(
            main, instance="generated", keys=[FileMasterKey.read(key_file)])
        made = Nora(None, None, owner, None, world)  # type: ignore[arg-type]

        async def _trial(value: SecretValue) -> Tried:
            return made.answers.get(value.reveal(), Tried("turned_away"))

        made.connecting = Connecting(
            ConnectionDesk(main, custody), known, lambda _used: {}, custody=custody,
            trials={"telegram": _trial, "tavily": _trial})
        loop = SettingsLoop(main, path, LiveSettings(cfg, path), by_management=None,
                            sleep=lambda _: asyncio.sleep(0.02))
        deps = SimpleNamespace(
            registry=AdapterRegistry(adapters={}, identities={}), record_store=FakeRecordStore(),
            doctrine_store=None, bridge_runtime=None, operator=parts)
        made.private = await aiohttp_client(build_private_door(
            routes=private_routes(deps), operations=private_operations(deps),
            metrics=Metrics(), token=TOKEN, services=Services([(SERVICE, RECOGNISER)])))
        theirs: dict[str, Any] = {
            "bindings": world.bindings, "sessions": world.sessions, "topology": world.topology,
            "authority": world.authority, "settings": parts.settings, "prices": parts.prices,
            "features": parts.features,
            "connections": door_connections(
                cfg, door, world.policy, parts.connections.health, parts.connections.names)}
        made.public = await aiohttp_client(build_public_door(
            routes=public_routes(**theirs, usage=parts.usage, setup=parts.setup),
            operations=public_operations(
                **theirs, statements=world.statements, fresh_proof_seconds=300,
                documents=SimpleNamespace(), document_readers=SimpleNamespace()),
            metrics=Metrics(), bindings=world.bindings, sessions=world.sessions))
        running = asyncio.create_task(loop.run())
        try:
            yield made
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            for engine in (main, door, owner):
                await engine.dispose()


CREDENTIAL, RECOGNISER = issue_service_credential()
#: A service that may use the whole contract, as far as a registration can say.
SERVICE = ServiceRegistration(
    name="generated-service", contracts=frozenset({ContractName.MANAGEMENT, ContractName.SYSTEM}))


async def test_the_operator_reads_all_that_is_managed_here(nora: Nora) -> None:
    for path in READS:
        response = await nora.private.get(path, headers=OPERATOR)
        body = await response.json()
        assert (response.status, body["outcome"]) == (200, "ok"), (path, body)
    assert (await nora.one(READS[0], "llm.model"))["value"] == "generated/model"


async def test_a_setting_is_changed_by_the_operator_and_told_as_done_at_the_host(
    nora: Nora,
) -> None:
    id_ = str(uuid4())
    said = await nora.ask("set_setting", id_=id_, **CHANGES["set_setting"])
    assert (said["outcome"], said["payload"]["reason"]) == ("complete", None), said
    item = await nora.one(READS[0], "llm.model")
    assert (item["value"], item["changed_by"], item["at_host"]) == ("new/model", None, False)
    assert item["changed_at"]
    assert (await nora.read(f"{OPERATIONS}/{id_}"))["payload"] == said["payload"]
    [change] = await nora.items(f"{READS[2]}?limit=1")
    assert (change["subject"], change["after"], change["by"]) == ("llm.model", "new/model", None)
    assert [tuple(row) for row in await nora.sql(
        "SELECT actor FROM managed_operation WHERE kind = 'change_settings'")] == [
            (OPERATOR_ACTOR,)]

    stale = await nora.ask("set_setting", **CHANGES["set_setting"])
    assert (stale["outcome"], stale["payload"]["current"]) == ("rejected", "new/model")
    back = await nora.ask("unset_setting", subject="search.provider", seen="exa")
    assert back["outcome"] == "complete"


async def test_a_request_of_somebody_is_not_carried_out_where_nobody_can_be_asked_about(
    nora: Nora,
) -> None:
    """The loop here knows no people: it carries out the operator's requests and nobody else's."""
    asked, id_ = SqlSettingRequests(nora.owner), uuid4()
    await asked.ask_setting(
        id_, person_id="wsadmin", name="llm.model", value="new/model", seen="generated/model")
    async with asyncio.timeout(10):
        while (found := await asked.setting_request(  # noqa: ASYNC110 — the loop tells nobody
                id_, person_id="wsadmin")) is None or (
                found.state in ("asked", "taken")):
            await asyncio.sleep(0.02)
    assert found.state == "denied"
    assert (await nora.one(READS[0], "llm.model"))["value"] == "generated/model"


async def test_prices_and_features_are_changed_and_taken_back_by_the_operator(
    nora: Nora,
) -> None:
    refused = await nora.ask("set_price", **CHANGES["set_price"])
    assert refused["payload"]["reason"] == "stale_revision"
    of = {**CHANGES["set_price"], "revision": refused["payload"]["revision"]}
    done = await nora.ask("set_price", **of)
    assert done["outcome"] == "complete", done
    price = await nora.one(READS[4], "a/model")
    assert (price["price"], price["own"][0]["set_by"]) == (RATES, None)
    assert (await nora.read(f"{OPERATIONS}/{done['payload']['id']}"))["payload"] == {
        **done["payload"], "revision": None}
    gone = await nora.ask("unset_price", subject="a/model", revision=price["revision"])
    assert gone["outcome"] == "complete"

    for kind, on in (("turn_on_feature", True), ("turn_off_feature", False)):
        switched = await nora.ask(kind, subject="gallery")
        assert switched["outcome"] == "complete"
        [setup] = await nora.items(READS[8])
        [gallery] = setup["features"]
        assert (gallery["on"], gallery["changed_by"]) == (on, None)
        assert gallery["changed_at"] == switched["payload"]["recorded_at"]

    actors = await nora.sql("SELECT actor FROM managed_operation WHERE kind LIKE '%_price' "
                            "UNION ALL SELECT person_id FROM feature_change")
    assert [row[0] for row in actors] == [OPERATOR_ACTOR] * 5


async def test_a_credential_is_sealed_at_the_private_door_and_its_value_is_nowhere_else(
    nora: Nora, caplog: pytest.LogCaptureFixture, server_spans: Any,
) -> None:
    marker, answers = "log-marker-73be", []
    caplog.set_level(logging.DEBUG, logger="sqlalchemy")
    nora.answers[VALUE] = Tried("works")
    with caplog.at_level(logging.DEBUG), root_span("operator.test", marker=marker):
        logging.getLogger("nora.test").info(marker)
        given = await nora.give("tavily", "key", VALUE)
        [sealed] = await nora.sql("SELECT state, sealed_value FROM credential")
        assert sealed.state == "candidate" and VALUE.encode() not in bytes(sealed.sealed_value)
        answers += [given, await nora.became(given)]
        turned_away = await nora.give("tavily", "key", OTHER)
        answers += [turned_away, await nora.became(turned_away)]
        malformed = await nora.private.post(OPERATIONS, headers=OPERATOR, json={
            "id": str(uuid4()), "kind": "give_credential", "subject": "tavily",
            "values": {"key": f"{VALUE} x"}, "revision": "none"})
        answers += [malformed.status, await malformed.text()]
        answers += [await nora.items(path) for path in (READS[2], READS[3])]
    assert answers[1] == ("complete", None) and answers[3] == ("rejected", "turned_away")

    shown = await nora.one(READS[3], "tavily")
    assert (shown["state"], shown["credential"]["by"]) == ("connected", None)
    assert shown["credential"]["since"]
    gave = await nora.sql("SELECT act, person_id, process FROM credential_event "
                          "WHERE act = 'give'")
    assert [tuple(row) for row in gave] == [("give", None, OPERATOR_ACTOR)] * 2
    assert {row[0] for row in await nora.sql(
        "SELECT actor FROM managed_operation WHERE kind = 'give_credential'")} == {OPERATOR_ACTOR}

    tables = [row[0] for row in await nora.sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    rows = "\n".join([str(row[0]) for table in tables
                      for row in await nora.sql(f'SELECT t::text FROM "{table}" t')])  # noqa: S608
    finished = server_spans.get_finished_spans()
    assert len([span for span in finished if span.kind is SpanKind.SERVER
                and OPERATIONS in str(dict(span.attributes))
                and "POST" in str(dict(span.attributes))]) == 3  # each that carried a value
    spans = "\n".join(f"{span.name} {dict(span.attributes)} {span.status.description} "
                      f"{[(event.name, dict(event.attributes)) for event in span.events]}"
                      for span in finished)
    logs = "\n".join([caplog.text, *(repr(vars(record)) for record in caplog.records)])
    # Each place holds something of what went on, so an empty one hides nothing.
    for name, place, sign in (("answers", repr(answers), "tavily"),
                              ("rows", rows, "give_credential"), ("spans", spans, marker),
                              ("logs", logs, marker)):
        assert sign in place, name
        for value in (VALUE, OTHER, VALUE.encode().hex()):
            assert value not in place, name


async def test_the_operator_connects_a_first_account_pauses_and_ends_it(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", "token", VALUE)
    await nora.connecting.once()
    waits = await nora.one(READS[3], "telegram")
    assert (waits["state"], waits["trying"]) == ("waiting", given["id"])
    accepted = (await nora.ask("accept_account", subject="telegram", trying=given["id"],
                               account=HERS.name))["payload"]
    assert await nora.became(accepted) == ("complete", None)
    for kind, state in (("pause_connection", "paused"), ("resume_connection", "connected"),
                        ("disconnect", "not_set_up")):
        revision = (await nora.one(READS[3], "telegram"))["revision"]
        asked = (await nora.ask(kind, subject="telegram", revision=revision))["payload"]
        assert await nora.became(asked) == ("complete", None), kind
        assert (await nora.one(READS[3], "telegram"))["state"] == state


async def test_the_public_door_refuses_the_operator_and_asks_people_for_a_fresh_proof(
    nora: Nora,
) -> None:
    for path in READS:
        assert (await nora.public.get(path, headers=OPERATOR)).status == 401, path
        answer = await nora.public.get(path, headers=_h("wsadmin"))
        assert (answer.status, (await answer.json())["outcome"]) == (200, "ok"), path
        lesser = await nora.public.get(path, headers=_h("bob"))
        assert (await lesser.json())["outcome"] == "nothing_found", path
    before = await nora.sql("SELECT count(*) FROM managed_operation")
    nora.signed_in(datetime.now(UTC) - timedelta(hours=1))
    for kind, of in CHANGES.items():
        body = {"id": str(uuid4()), "kind": kind, **of}
        refused = await nora.public.post(OPERATIONS, headers=OPERATOR, json=body)
        assert refused.status == 401, kind
        person = await nora.public.post(OPERATIONS, headers=_h("wsadmin"), json=body)
        assert (person.status, (await person.json())["error"]) == (
            403, "fresh_proof_required"), kind
    assert await nora.sql("SELECT count(*) FROM managed_operation") == before
    assert not await nora.sql("SELECT 1 FROM setting_request UNION ALL "
                              "SELECT 1 FROM feature_change")

    nora.signed_in(datetime.now(UTC))
    body = {"id": str(uuid4()), "kind": "set_price", **CHANGES["set_price"]}
    taken = await nora.public.post(OPERATIONS, headers=_h("wsadmin"), json=body)
    assert (taken.status, (await taken.json())["payload"]["reason"]) == (200, "stale_revision")


async def test_nobody_but_the_operator_has_these_routes_on_the_private_door(nora: Nora) -> None:
    service = {"Authorization": f"Bearer {CREDENTIAL}"}
    change = {"id": str(uuid4()), "kind": "turn_on_feature", "subject": "gallery"}
    for caller, status in ((_h("wsadmin"), 401), ({}, 401), (service, 404)):
        for path in READS:
            assert (await nora.private.get(path, headers=caller)).status == status, path
        assert (await nora.private.post(
            OPERATIONS, headers=caller, json=change)).status == status
    assert not await nora.sql("SELECT 1 FROM feature_change")


async def test_an_operators_route_can_not_be_opened_to_the_internet(nora: Nora) -> None:
    parts = OperatorParts(features=SimpleNamespace(), setup=SimpleNamespace())  # type: ignore[arg-type]
    for opened in ({"routes": operator_routes(parts)},
                   {"routes": (), "operations": operator_operations(parts)}):
        with pytest.raises(ValueError, match="public door serves only person routes"):
            build_public_door(**opened, metrics=Metrics(), bindings=None, sessions=None)  # type: ignore[arg-type]


def test_a_part_that_is_not_here_has_no_route_and_the_door_opens_without_any() -> None:
    held: dict[str, Any] = {
        "registry": AdapterRegistry(adapters={}, identities={}), "record_store": None,
        "doctrine_store": None}
    bare = SimpleNamespace(**held)
    assert [route.collection for route in private_routes(bare)] == ["health", "own-credentials"]
    assert private_operations(bare) == ()
    some = SimpleNamespace(**held, operator=OperatorParts(features=SimpleNamespace()))  # type: ignore[arg-type]
    assert len(private_routes(some)) == 2
    assert [route.stable_name for route in private_operations(some)] == ["feature_operations"]
